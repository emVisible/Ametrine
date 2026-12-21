"""交付契约：版本化 TaskSpec 预设与确定性交付前检查（preflight）。

这里的规则刻意是纯函数 + 明确失败原因：
* 预设是内置只读表（`standard` / `code_change` / `report`），任务创建时解析为快照
  存进任务 meta；以后调整预设版本不会悄悄改变已创建任务的口径。
* preflight 只做能确定性复现的检查：报告就绪、必需证据、最少产物数、产物存在/非空/
  指纹一致，以及文档类预设的占位符扫描。没有发现问题时调用方不显示任何提示。
* 不自动改写文件、不静默放行；用户可在控制完成时显式给出 preflight_override_reason，
  由服务层把忽略原因与 findings 记入任务 meta / 事件 / 审计。
"""

from __future__ import annotations

import functools
import hashlib
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import anyio
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.build import files
from src.models import (
    Artifact,
    BuildSession,
    BuildWorkspace,
    PaEvidence,
    PaTask,
    PaTaskReport,
)

DELIVERY_PRESETS: dict[str, dict[str, Any]] = {
    "standard": {
        "preset": "standard",
        "version": 1,
        "min_artifacts": 0,
        "required_evidence": [],
        "scan_placeholders": False,
    },
    "code_change": {
        "preset": "code_change",
        "version": 1,
        "min_artifacts": 0,
        "required_evidence": ["test"],
        "scan_placeholders": False,
    },
    "report": {
        "preset": "report",
        "version": 1,
        "min_artifacts": 1,
        "required_evidence": [],
        "scan_placeholders": True,
    },
}

PLACEHOLDER_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("placeholder_todo", re.compile(r"\bTODO\b")),
    ("placeholder_tbd", re.compile(r"\bTBD\b")),
    ("placeholder_fixme", re.compile(r"\bFIXME\b")),
    ("placeholder_zh", re.compile(r"待补充|待填写|待完善")),
    ("placeholder_template", re.compile(r"\{\{[^{}\n]{1,80}\}\}")),
    ("placeholder_bracket", re.compile(r"\[(?:插入|占位)[^\]]*\]")),
)
TEXT_SUFFIXES = {
    ".md",
    ".mdx",
    ".markdown",
    ".txt",
    ".rst",
    ".html",
    ".htm",
}
MAX_PREFLIGHT_SCAN_BYTES = 512 * 1024
MAX_PLACEHOLDER_FINDINGS = 20


def _preset_copy(preset: dict[str, Any]) -> dict[str, Any]:
    return {
        "preset": preset["preset"],
        "version": int(preset["version"]),
        "min_artifacts": int(preset.get("min_artifacts") or 0),
        "required_evidence": list(preset.get("required_evidence") or []),
        "scan_placeholders": bool(preset.get("scan_placeholders")),
    }


def list_presets() -> list[dict[str, Any]]:
    return [_preset_copy(p) for p in DELIVERY_PRESETS.values()]


def resolve_contract(preset_id: Optional[str] = None) -> dict[str, Any]:
    key = str(preset_id or "").strip() or "standard"
    preset = DELIVERY_PRESETS.get(key)
    if preset is None:
        raise HTTPException(status_code=422, detail=f"未知交付预设：{key}")
    return _preset_copy(preset)


def contract_prompt_lines(contract: Optional[dict[str, Any]]) -> list[str]:
    if not isinstance(contract, dict) or not contract.get("preset"):
        return []
    lines = [
        f"交付契约：{contract.get('preset')} v{int(contract.get('version') or 1)}",
    ]
    min_artifacts = int(contract.get("min_artifacts") or 0)
    if min_artifacts > 0:
        lines.append(f"- 至少交付 {min_artifacts} 个非空产物文件（放在工作区）")
    for kind in contract.get("required_evidence") or []:
        lines.append(
            f'- 必须提交 {kind} 证据（通过 pa_evidence_add kind="{kind}"，或在报告 evidence 中给出 "{kind}"）'
        )
    if contract.get("scan_placeholders"):
        lines.append("- 交付文本中不得残留 TODO / TBD / FIXME / 待补充 / {{占位符}}")
    lines.append(
        "- 完成后通过 pa_task_report 提交 state=ready 报告并附产物路径/证据；"
        "交付前会按契约做确定性检查，未通过需修复或由用户显式忽略。"
    )
    return lines


def scan_placeholders(
    text: str, *, max_findings: int = MAX_PLACEHOLDER_FINDINGS
) -> list[dict[str, Any]]:
    """逐行扫描常见未完成占位内容；返回 code/line/column/token（上限内）。"""
    findings: list[dict[str, Any]] = []
    if not text:
        return findings
    limit = max(1, int(max_findings))
    for lineno, line in enumerate(text.splitlines(), start=1):
        for code, pattern in PLACEHOLDER_PATTERNS:
            for match in pattern.finditer(line):
                token = match.group(0).strip()
                if not token:
                    continue
                findings.append(
                    {
                        "code": code,
                        "line": lineno,
                        "column": match.start() + 1,
                        "token": token[:80],
                    }
                )
                if len(findings) >= limit:
                    return findings
    return findings


def _inspect_artifact_file(
    workspace: BuildWorkspace,
    path: str,
    *,
    scan_placeholders_for_text: bool,
) -> dict[str, Any]:
    target = files.resolve_workspace_file(workspace, path)
    stat = target.stat()
    digest = hashlib.sha256()
    with target.open("rb") as handle:
        while True:
            block = handle.read(1024 * 1024)
            if not block:
                break
            digest.update(block)
    placeholders: list[dict[str, Any]] = []
    if (
        scan_placeholders_for_text
        and stat.st_size > 0
        and stat.st_size <= MAX_PREFLIGHT_SCAN_BYTES
        and target.suffix.lower() in TEXT_SUFFIXES
    ):
        raw = target.read_bytes()
        if b"\x00" not in raw:
            try:
                text_value = raw.decode("utf-8")
            except UnicodeDecodeError:
                text_value = ""
            if text_value:
                placeholders = scan_placeholders(text_value)
    return {
        "size": int(stat.st_size),
        "sha256": digest.hexdigest(),
        "placeholders": placeholders,
    }


async def run_preflight(
    db: AsyncSession,
    task: PaTask,
    report: PaTaskReport | None,
    contract: dict[str, Any],
) -> dict[str, Any]:
    """按契约对最新报告、证据与产物做确定性检查。"""
    findings: list[dict[str, Any]] = []
    if report is None or report.state != "ready":
        findings.append(
            {
                "code": "report_not_ready",
                "message": "最新交付报告尚未就绪（需要 state=ready）",
            }
        )

    evidence_rows = (
        await db.execute(select(PaEvidence).where(PaEvidence.task_id == task.id))
    ).scalars().all()
    evidence_kinds = {
        str(row.kind or "").strip().lower()
        for row in evidence_rows
        if str(row.kind or "").strip()
    }
    report_evidence = dict(report.evidence or {}) if report is not None else {}
    report_evidence_lower = {str(k).strip().lower(): v for k, v in report_evidence.items()}
    for kind in contract.get("required_evidence") or []:
        key = str(kind).strip().lower()
        if key not in evidence_kinds and not bool(report_evidence_lower.get(key)):
            findings.append(
                {
                    "code": "missing_evidence",
                    "evidence_kind": str(kind),
                    "message": (
                        f"缺少 {kind} 证据：请通过 pa_evidence_add 提交，"
                        f"或在报告 evidence 中提供「{kind}」"
                    ),
                }
            )

    session = (
        await db.get(BuildSession, task.build_session_id)
        if task.build_session_id
        else None
    )
    workspace = (
        await db.get(BuildWorkspace, session.workspace_id) if session is not None else None
    )
    active_artifacts: list[Artifact] = []
    if session is not None:
        active_artifacts = list(
            (
                await db.execute(
                    select(Artifact)
                    .where(
                        Artifact.session_id == session.id,
                        Artifact.deleted_at.is_(None),
                    )
                    .order_by(Artifact.path.asc())
                )
            ).scalars().all()
        )

    candidates: dict[str, dict[str, Any]] = {}
    for row in active_artifacts:
        candidates[row.path] = {
            "path": row.path,
            "sha256": row.sha256 or "",
            "expected_size": row.size,
        }
    raw_artifacts = report_evidence.get("artifacts")
    if isinstance(raw_artifacts, list):
        for item in raw_artifacts:
            if isinstance(item, str):
                path = item.strip()
                if path and path not in candidates:
                    candidates[path] = {"path": path, "sha256": ""}
            elif isinstance(item, dict):
                path = str(item.get("path") or "").strip()
                if not path:
                    continue
                entry = candidates.setdefault(path, {"path": path, "sha256": ""})
                if item.get("sha256"):
                    entry["sha256"] = str(item["sha256"])
                if item.get("size") is not None:
                    try:
                        entry["expected_size"] = int(item["size"])
                    except (TypeError, ValueError):
                        pass
    for row in evidence_rows:
        if str(row.kind or "").strip().lower() != "artifact":
            continue
        ref = str(row.ref or "").strip()
        if not ref or ref.startswith("/") or "://" in ref:
            continue
        entry = candidates.setdefault(ref, {"path": ref, "sha256": ""})
        if row.hash:
            entry["sha256"] = str(row.hash)

    scan_text = bool(contract.get("scan_placeholders"))
    valid_artifacts = 0
    for path in sorted(candidates):
        entry = candidates[path]
        if workspace is None:
            findings.append(
                {
                    "code": "workspace_missing",
                    "path": path,
                    "message": f"{path}: 产物所属项目不存在，无法核验",
                }
            )
            continue
        try:
            inspected = await anyio.to_thread.run_sync(
                functools.partial(
                    _inspect_artifact_file,
                    workspace,
                    path,
                    scan_placeholders_for_text=scan_text,
                )
            )
        except files.WorkspaceError as exc:
            code = "artifact_missing" if exc.status_code == 404 else "artifact_invalid"
            findings.append(
                {"code": code, "path": path, "message": f"{path}: {exc.detail}"}
            )
            continue
        except OSError as exc:
            findings.append(
                {
                    "code": "artifact_invalid",
                    "path": path,
                    "message": f"{path}: 无法读取产物（{exc}）",
                }
            )
            continue
        if inspected["size"] == 0:
            findings.append(
                {
                    "code": "artifact_empty",
                    "path": path,
                    "message": f"{path}: 产物是空文件（0 字节）",
                }
            )
            continue
        expected_sha = str(entry.get("sha256") or "")
        if expected_sha and inspected["sha256"] != expected_sha:
            findings.append(
                {
                    "code": "artifact_changed",
                    "path": path,
                    "sha256": inspected["sha256"],
                    "expected_sha256": expected_sha,
                    "message": f"{path}: 产物内容与登记指纹不一致（生成后可能被改动）",
                }
            )
        valid_artifacts += 1
        for item in inspected["placeholders"]:
            findings.append(
                {
                    "code": item["code"],
                    "path": path,
                    "line": item["line"],
                    "column": item["column"],
                    "token": item["token"],
                    "message": f"{path}:{item['line']} 残留占位内容「{item['token']}」",
                }
            )

    min_artifacts = int(contract.get("min_artifacts") or 0)
    if valid_artifacts < min_artifacts:
        findings.append(
            {
                "code": "missing_artifacts",
                "expected": min_artifacts,
                "actual": valid_artifacts,
                "message": f"至少需要 {min_artifacts} 个非空产物文件，当前 {valid_artifacts} 个",
            }
        )

    return {
        "ok": not findings,
        "contract": contract,
        "findings": findings,
        "checked_at": datetime.now(timezone.utc).isoformat(),
    }
