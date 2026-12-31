"""PA 项目理解簇：PaProjectLog understanding 事件归约、派生投影与证据/失效校验。"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from typing import Any, Optional
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.build import files as build_files
from src.models import (
    BuildWorkspace,
    PaProjectLog,
    PaProjectUnderstanding,
)
from src.pa.export import redact
from src.personal.typed import looks_like_credential

UNDERSTANDING_KINDS = (
    "architecture",
    "invariant",
    "command",
    "domain_rule",
    "gotcha",
    "failed_attempt",
    "root_cause",
    "pattern",
)
UNDERSTANDING_SCOPE_TYPES = ("repo", "path", "symbol", "topic")
UNDERSTANDING_STATUSES = ("candidate", "active", "superseded", "retracted")
UNDERSTANDING_VERIFICATIONS = ("inferred", "evidenced", "verified")
UNDERSTANDING_LOG_KIND = "understanding"
UNDERSTANDING_LOG_KINDS = (
    UNDERSTANDING_LOG_KIND,
    "understanding_confirm",
    "understanding_reject",
    "understanding_supersede",
    "understanding_retract",
    "understanding_verify",
)
MAX_TEXT = 600
MAX_SCOPE_VALUE = 200
MAX_EVIDENCE = 8
MAX_DEPS = 12
MAX_DISTILL_CLAIMS = 5

# 本地绝对路径（POSIX 单斜杠路径 / home / Windows 盘符 / UNC / file://）不得进入项目理解。
_LOCAL_PATH_RES = (
    re.compile(r"(?<![\w:/])/(?!/)[^\s\"'<>()\[\]{}，。；：！？]+"),
    re.compile(r"(?<![\w])~[\\/]"),
    re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:[\\/]"),
    re.compile(r"\\\\[A-Za-z0-9._-]+\\"),
    re.compile(r"(?i)\bfile://"),
)


def contains_local_absolute_path(text: Any) -> bool:
    body = str(text or "")
    return any(pattern.search(body) for pattern in _LOCAL_PATH_RES)


async def lock_workspace(db: AsyncSession, workspace_id: UUID) -> None:
    """在事务内锁住工作区行，串行化同一工作区的理解写入/重建/蒸馏。"""
    await db.execute(
        select(BuildWorkspace.id)
        .where(BuildWorkspace.id == workspace_id)
        .with_for_update()
    )


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: Any) -> Optional[datetime]:
    if value is None:
        return None
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _iso(value: Any) -> Optional[str]:
    if value is None:
        return None
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


def _parse_uuid(value: Any) -> Optional[UUID]:
    if isinstance(value, UUID):
        return value
    if not value:
        return None
    try:
        return UUID(str(value))
    except (TypeError, ValueError):
        return None


def _parse_int(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def clean_claim_text(raw: Any, *, min_len: int = 1) -> str:
    text = " ".join(str(raw or "").split())
    if not text or len(text) < min_len or len(text) > MAX_TEXT:
        raise HTTPException(
            status_code=422,
            detail=f"理解内容需要 {min_len}–{MAX_TEXT} 字符",
        )
    if looks_like_credential(text):
        raise HTTPException(status_code=422, detail="检测到凭据/密钥内容，拒绝写入项目理解")
    if contains_local_absolute_path(text):
        raise HTTPException(status_code=422, detail="项目理解不能包含本地绝对路径")
    cleaned = str(redact(text)).strip()
    if not cleaned or len(cleaned) > MAX_TEXT:
        raise HTTPException(status_code=422, detail="理解内容不合法")
    return cleaned


def clean_scope(raw: Any) -> dict[str, str]:
    if not isinstance(raw, dict):
        raise HTTPException(status_code=422, detail="scope 必须是对象")
    stype = str(raw.get("type") or "").strip()
    if stype not in UNDERSTANDING_SCOPE_TYPES:
        raise HTTPException(status_code=422, detail="scope.type 不合法")
    value = str(raw.get("value") or "").strip()
    if stype == "repo" and not value:
        value = "repo"
    if stype == "path":
        value = clean_rel_path(value)
    if not value or len(value) > MAX_SCOPE_VALUE:
        raise HTTPException(status_code=422, detail="scope.value 不合法")
    if any(ch in value for ch in ("\x00", "\r", "\n")):
        raise HTTPException(status_code=422, detail="scope.value 不合法")
    if contains_local_absolute_path(value):
        raise HTTPException(status_code=422, detail="scope.value 不能包含本地绝对路径")
    return {"type": stype, "value": str(redact(value))[:MAX_SCOPE_VALUE]}


def clean_rel_path(raw: Any) -> str:
    rel = str(raw or "").strip().replace("\\", "/")
    if not rel or "\x00" in rel:
        raise HTTPException(status_code=422, detail="证据文件路径不合法")
    if rel.startswith("/") or rel.startswith("~"):
        raise HTTPException(status_code=422, detail="证据只接受项目内相对路径")
    parts = [part for part in rel.split("/") if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        raise HTTPException(status_code=422, detail="证据路径不能越过项目根")
    return "/".join(parts)


def hash_workspace_file(workspace: BuildWorkspace, rel_path: str) -> str:
    path = clean_rel_path(rel_path)
    try:
        target = build_files.resolve_workspace_file(workspace, path)
    except build_files.WorkspaceError as exc:
        raise HTTPException(status_code=422, detail=exc.detail) from exc
    digest = hashlib.sha256()
    try:
        with target.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                digest.update(chunk)
    except OSError as exc:
        raise HTTPException(status_code=422, detail="证据文件无法读取") from exc
    return digest.hexdigest()


async def normalize_evidence_and_deps(
    db: AsyncSession, workspace: BuildWorkspace, raw: Any
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    if not isinstance(raw, list) or not raw:
        raise HTTPException(status_code=422, detail="至少需要一条证据")
    if len(raw) > MAX_EVIDENCE:
        raise HTTPException(status_code=422, detail=f"证据最多 {MAX_EVIDENCE} 条")
    evidence: list[dict[str, Any]] = []
    deps: list[dict[str, Any]] = []
    seen_deps: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            raise HTTPException(status_code=422, detail="证据条目必须是对象")
        etype = str(item.get("type") or "").strip()
        if etype == "file":
            path = clean_rel_path(item.get("path"))
            digest = hash_workspace_file(workspace, path)
            entry: dict[str, Any] = {"type": "file", "path": path, "sha256": digest}
            note = item.get("note")
            if note:
                note_text = str(redact(str(note))).strip()[:200]
                if contains_local_absolute_path(note_text):
                    raise HTTPException(status_code=422, detail="证据备注不能包含本地绝对路径")
                entry["note"] = note_text
            if path not in seen_deps:
                if len(deps) >= MAX_DEPS:
                    raise HTTPException(status_code=422, detail=f"依赖文件最多 {MAX_DEPS} 个")
                deps.append({"path": path, "sha256": digest})
                seen_deps.add(path)
        elif etype == "log":
            log_id = _parse_int(item.get("log_id"))
            if log_id is None:
                raise HTTPException(status_code=422, detail="log 证据需要合法 log_id")
            row = await db.get(PaProjectLog, log_id)
            if row is None or row.workspace_id != workspace.id:
                raise HTTPException(status_code=422, detail="证据日志不存在或不属于当前项目")
            entry = {"type": "log", "log_id": log_id}
        elif etype in ("commit", "test", "session", "task", "proposal"):
            ref = str(item.get("ref") or "").strip()
            if not ref or len(ref) > 200:
                raise HTTPException(status_code=422, detail=f"{etype} 证据需要 ref（1–200 字符）")
            if contains_local_absolute_path(ref):
                raise HTTPException(status_code=422, detail="证据 ref 不能包含本地绝对路径")
            entry = {"type": etype, "ref": str(redact(ref))[:200]}
            if etype == "test":
                result = str(item.get("result") or "").strip()
                if result in ("passed", "failed", "unknown"):
                    entry["result"] = result
        elif etype == "note":
            # 非代码/文档型项目（知识工作）常用「客户邮件 2026-12-20」这类来源说明；
            # 只存储脱敏短文本、不产生文件依赖（static freshness），绝不接受本地绝对路径。
            note = str(item.get("note") or "").strip()
            if not note or len(note) > 200:
                raise HTTPException(status_code=422, detail="note 证据需要 1–200 字说明")
            if contains_local_absolute_path(note):
                raise HTTPException(status_code=422, detail="证据说明不能包含本地绝对路径")
            entry = {"type": "note", "note": str(redact(note))[:200]}
        else:
            raise HTTPException(status_code=422, detail="证据类型不合法")
        evidence.append(entry)
    if not deps:
        # 纯事件/命令/约定类 claim 允许无文件依赖（static freshness）
        deps = []
    return evidence, deps


def check_depends_freshness(
    workspace: BuildWorkspace, depends_on: Any
) -> Optional[str]:
    if not isinstance(depends_on, list) or not depends_on:
        return None
    for dep in depends_on:
        if not isinstance(dep, dict):
            return "invalid_dependency"
        path = str(dep.get("path") or "").strip()
        expected = str(dep.get("sha256") or "").strip()
        if not path or not expected:
            return "invalid_dependency"
        try:
            target = build_files.resolve_workspace_file(workspace, path)
        except build_files.WorkspaceError:
            return f"file_unavailable:{path}"
        digest = hashlib.sha256()
        try:
            with target.open("rb") as fh:
                for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                    digest.update(chunk)
        except OSError:
            return f"file_unavailable:{path}"
        if digest.hexdigest() != expected:
            return f"file_changed:{path}"
    return None


def claim_freshness(
    workspace: BuildWorkspace, claim: Any
) -> dict[str, Any]:
    deps = claim.get("depends_on") if isinstance(claim, dict) else claim.depends_on
    deps_list = deps if isinstance(deps, list) else []
    if not deps_list:
        return {
            "fresh": True,
            "stale": False,
            "state": "static",
            "stale_reason": None,
        }
    reason = check_depends_freshness(workspace, deps_list)
    return {
        "fresh": reason is None,
        "stale": reason is not None,
        "state": "fresh" if reason is None else "stale",
        "stale_reason": reason,
    }


async def refresh_stale_rows(
    db: AsyncSession,
    workspace: BuildWorkspace,
    rows: list[PaProjectUnderstanding],
    *,
    commit: bool = True,
) -> None:
    changed = False
    now = _now()
    for row in rows:
        if row.status != "active":
            if row.stale_at is not None or row.stale_reason is not None:
                row.stale_at = None
                row.stale_reason = None
                changed = True
            continue
        info = claim_freshness(workspace, row)
        if info["stale"]:
            if row.stale_at is None:
                row.stale_at = now
                changed = True
            if row.stale_reason != info["stale_reason"]:
                row.stale_reason = info["stale_reason"]
                changed = True
        else:
            if row.stale_at is not None or row.stale_reason is not None:
                row.stale_at = None
                row.stale_reason = None
                changed = True
    if changed and commit:
        await db.commit()


def _claim_from_payload(
    *,
    workspace_id: UUID,
    log: PaProjectLog,
    payload: dict[str, Any],
    status: str,
) -> Optional[dict[str, Any]]:
    cid = _parse_uuid(payload.get("claim_id"))
    if cid is None:
        return None
    created = _aware(log.created_at) or _now()
    scope = payload.get("scope") if isinstance(payload.get("scope"), dict) else {}
    evidence = payload.get("evidence") if isinstance(payload.get("evidence"), list) else []
    depends = payload.get("depends_on") if isinstance(payload.get("depends_on"), list) else []
    verification = str(payload.get("verification") or "evidenced")
    if verification not in UNDERSTANDING_VERIFICATIONS:
        verification = "evidenced"
    confirmed_at = _aware(payload.get("confirmed_at"))
    if status == "active":
        confirmed_at = confirmed_at or created
    valid_from = _aware(payload.get("valid_from")) or created
    confirmed_by = _parse_int(payload.get("confirmed_by"))
    if status == "active" and confirmed_by is None:
        confirmed_by = log.user_id
    return {
        "id": str(cid),
        "workspace_id": str(workspace_id),
        "source_log_id": int(log.id),
        "kind": str(payload.get("kind") or "pattern"),
        "text": str(payload.get("text") or ""),
        "scope": dict(scope),
        "evidence": list(evidence),
        "depends_on": list(depends),
        "status": status,
        "verification": verification,
        "origin": str(payload.get("origin") or "manual"),
        "model_meta": payload.get("model_meta") if isinstance(payload.get("model_meta"), dict) else None,
        "created_by": log.user_id,
        "confirmed_by": confirmed_by,
        "superseded_by": None,
        "created_at": created,
        "updated_at": created,
        "confirmed_at": confirmed_at,
        "last_verified_at": _aware(payload.get("last_verified_at")),
        "valid_from": valid_from,
        "invalid_at": None,
        "stale_at": None,
        "stale_reason": None,
    }


def reduce_understanding(
    workspace_id: UUID, logs: list[PaProjectLog]
) -> dict[str, dict[str, Any]]:
    claims: dict[str, dict[str, Any]] = {}
    for row in sorted(logs, key=lambda item: int(item.id)):
        kind = str(row.kind or "")
        if kind not in UNDERSTANDING_LOG_KINDS:
            continue
        payload = row.payload if isinstance(row.payload, dict) else {}
        created = _aware(row.created_at) or _now()
        log_status = str(row.status or "candidate")
        if kind == UNDERSTANDING_LOG_KIND:
            status = "active" if log_status == "applied" else "candidate"
            claim = _claim_from_payload(
                workspace_id=workspace_id,
                log=row,
                payload=payload,
                status=status,
            )
            if claim is None:
                continue
            claims[claim["id"]] = claim
            supersedes = _parse_uuid(payload.get("supersedes"))
            if supersedes is not None and str(supersedes) in claims:
                old = claims[str(supersedes)]
                old["status"] = "superseded"
                old["superseded_by"] = claim["id"]
                old["invalid_at"] = created
                old["updated_at"] = created
        elif kind == "understanding_supersede":
            target = _parse_uuid(payload.get("target_claim_id"))
            claim = _claim_from_payload(
                workspace_id=workspace_id,
                log=row,
                payload=payload,
                status="active",
            )
            if claim is None:
                continue
            if target is not None and str(target) in claims:
                old = claims[str(target)]
                old["status"] = "superseded"
                old["superseded_by"] = claim["id"]
                old["invalid_at"] = created
                old["updated_at"] = created
            claims[claim["id"]] = claim
        elif kind == "understanding_confirm":
            cid = _parse_uuid(payload.get("claim_id"))
            if cid is None or str(cid) not in claims:
                continue
            claim = claims[str(cid)]
            claim["status"] = "active"
            claim["confirmed_by"] = _parse_int(payload.get("confirmed_by")) or row.user_id
            claim["confirmed_at"] = _aware(payload.get("confirmed_at")) or created
            claim["invalid_at"] = None
            claim["updated_at"] = created
        elif kind in ("understanding_reject", "understanding_retract"):
            cid = _parse_uuid(payload.get("claim_id"))
            if cid is None or str(cid) not in claims:
                continue
            claim = claims[str(cid)]
            claim["status"] = "retracted"
            claim["invalid_at"] = created
            claim["updated_at"] = created
        elif kind == "understanding_verify":
            cid = _parse_uuid(payload.get("claim_id"))
            if cid is None or str(cid) not in claims:
                continue
            claim = claims[str(cid)]
            verification = str(payload.get("verification") or "verified")
            if verification in UNDERSTANDING_VERIFICATIONS:
                claim["verification"] = verification
            claim["last_verified_at"] = _aware(payload.get("verified_at")) or created
            claim["updated_at"] = created
    return claims


def _row_from_claim(claim: dict[str, Any]) -> PaProjectUnderstanding:
    return PaProjectUnderstanding(
        id=UUID(str(claim["id"])),
        workspace_id=UUID(str(claim["workspace_id"])),
        source_log_id=int(claim["source_log_id"]) if claim.get("source_log_id") else None,
        kind=str(claim["kind"])[:24],
        text=str(claim["text"]),
        scope=claim.get("scope") or {},
        evidence=claim.get("evidence") or [],
        depends_on=claim.get("depends_on") or [],
        status=str(claim["status"]),
        verification=str(claim.get("verification") or "inferred"),
        origin=str(claim.get("origin") or "manual")[:16],
        model_meta=claim.get("model_meta"),
        created_by=claim.get("created_by"),
        confirmed_by=claim.get("confirmed_by"),
        superseded_by=(
            UUID(str(claim["superseded_by"]))
            if claim.get("superseded_by")
            else None
        ),
        created_at=claim.get("created_at"),
        updated_at=claim.get("updated_at"),
        confirmed_at=claim.get("confirmed_at"),
        last_verified_at=claim.get("last_verified_at"),
        valid_from=claim.get("valid_from"),
        invalid_at=claim.get("invalid_at"),
        stale_at=claim.get("stale_at"),
        stale_reason=claim.get("stale_reason"),
    )


async def rebuild_project_understanding(
    db: AsyncSession, workspace_id: UUID, *, commit: bool = True
) -> list[PaProjectUnderstanding]:
    rows = (
        await db.execute(
            select(PaProjectLog)
            .where(
                PaProjectLog.workspace_id == workspace_id,
                PaProjectLog.kind.in_(UNDERSTANDING_LOG_KINDS),
            )
            .order_by(PaProjectLog.id.asc())
        )
    ).scalars().all()
    claims = reduce_understanding(workspace_id, list(rows))
    await db.execute(
        delete(PaProjectUnderstanding).where(
            PaProjectUnderstanding.workspace_id == workspace_id
        )
    )
    out: list[PaProjectUnderstanding] = []
    for claim in claims.values():
        row = _row_from_claim(claim)
        db.add(row)
        out.append(row)
    if commit:
        await db.commit()
    return out


def serialize_claim(
    row: Any, *, freshness: Optional[dict[str, Any]] = None
) -> dict[str, Any]:
    def val(key: str, default: Any = None) -> Any:
        if isinstance(row, dict):
            return row.get(key, default)
        return getattr(row, key, default)

    stale = val("stale_at") is not None
    reason = val("stale_reason")
    state = "stale" if stale else "unknown"
    if freshness is not None:
        stale = bool(freshness.get("stale"))
        reason = freshness.get("stale_reason")
        state = str(freshness.get("state") or state)
    stale_at_value = val("stale_at")
    if freshness is not None and not stale:
        stale_at_value = None
    return {
        "id": str(val("id")),
        "workspace_id": str(val("workspace_id")),
        "kind": str(val("kind") or ""),
        "text": str(val("text") or ""),
        "scope": dict(val("scope") or {}),
        "evidence": list(val("evidence") or []),
        "depends_on": list(val("depends_on") or []),
        "status": str(val("status") or "candidate"),
        "verification": str(val("verification") or "inferred"),
        "origin": str(val("origin") or "manual"),
        "model_meta": val("model_meta"),
        "superseded_by": (
            str(val("superseded_by")) if val("superseded_by") else None
        ),
        "created_at": _iso(val("created_at")),
        "updated_at": _iso(val("updated_at")),
        "confirmed_at": _iso(val("confirmed_at")),
        "last_verified_at": _iso(val("last_verified_at")),
        "valid_from": _iso(val("valid_from")),
        "invalid_at": _iso(val("invalid_at")),
        "stale_at": _iso(stale_at_value),
        "stale_reason": reason,
        "stale": stale,
        "freshness": state,
    }


def claim_dedupe_key(kind: str, scope: dict[str, Any], text: str) -> str:
    raw = f"{kind}\x1f{scope.get('type','')}:{scope.get('value','')}\x1f{' '.join(text.split())}"
    return "understanding:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()


def claim_payload(claim: dict[str, Any]) -> dict[str, Any]:
    return {
        "claim_id": str(claim["id"]),
        "kind": claim["kind"],
        "text": claim["text"],
        "scope": claim.get("scope") or {},
        "evidence": claim.get("evidence") or [],
        "depends_on": claim.get("depends_on") or [],
        "verification": claim.get("verification") or "evidenced",
        "origin": claim.get("origin") or "manual",
        "model_meta": claim.get("model_meta"),
        "confirmed_by": claim.get("confirmed_by"),
        "confirmed_at": _iso(claim.get("confirmed_at")),
        "valid_from": _iso(claim.get("valid_from")),
        "last_verified_at": _iso(claim.get("last_verified_at")),
    }
