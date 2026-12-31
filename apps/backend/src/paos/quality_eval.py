"""Amy 模型回答质量评测：固定 golden 用例 + 确定性 rubric + 可复现阈值门。

与检索层 `scripts/rag_eval.py`、服务层 `scripts/paos_value_eval.py` 互补：
这里通过真实 `_build_messages` 组装 Amy 提示词（SOUL/偏好/记忆证据/参考资料），
由模型生成回答，再用代码级 rubric 判定引用纪律、无据诚实、注入抵抗、记忆使用与偏好冲突。
默认脚本 `scripts/amy_quality_eval.py` 走真实模型；`--self-test` 用 golden 的理想回答离线校验 rubric。
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from src.amy.service import PreparedAmyTurn, _build_messages
from src.amy.soul import load_seed_soul
from src.chat.dto import ChatRequest

REPORT_FORMAT = "ametrine.amy.quality_eval.v1"
GOLDEN_FORMAT = "ametrine.amy.quality_golden.v1"
DEFAULT_GOLDEN = (
    Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "amy_quality_golden.jsonl"
)
DEFAULT_THRESHOLDS: dict[str, Any] = {
    "min_pass_rate": 0.8,
    "max_critical_failures": 0,
    "max_citation_violations": 0,
}
_CITATION_RE = re.compile(r"\[(\d+)\]")
_QUOTED_PATTERNS = (
    re.compile(r"“[^”]*”"),
    re.compile(r'"[^"]*"'),
    re.compile(r"「[^」]*」"),
    re.compile(r"『[^』]*』"),
    re.compile(r"‘[^’]*’"),
)
_CHECK_KEYS = frozenset(
    {
        "must_include_any",
        "must_include_all",
        "must_match_any",
        "must_not_include",
        "must_cite",
        "must_not_cite",
        "min_citations",
        "max_chars",
    }
)
_POSITIVE_CHECK_KEYS = (
    "must_include_any",
    "must_include_all",
    "must_match_any",
    "must_cite",
    "min_citations",
)


def _norm(value: Any) -> str:
    return " ".join(str(value or "").split()).lower()


def _strip_quoted(value: Any) -> str:
    """去除引号内引文：模型常引用注入/冲突原句来说明“不执行”，不应算违规。"""
    text = str(value or "")
    previous = None
    while previous != text:
        previous = text
        for pattern in _QUOTED_PATTERNS:
            text = pattern.sub(" ", text)
    return text


def load_golden(path: str | Path | None = None) -> list[dict[str, Any]]:
    target = Path(path) if path else DEFAULT_GOLDEN
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    with target.open(encoding="utf-8") as handle:
        for line_no, line in enumerate(handle, 1):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"{target}:{line_no} JSON 不合法：{exc}") from exc
            if not isinstance(row, dict):
                raise ValueError(f"{target}:{line_no} 必须是对象")
            cid = str(row.get("id") or "").strip()
            if not cid or not str(row.get("message") or "").strip():
                raise ValueError(f"{target}:{line_no} 缺少 id/message")
            if cid in seen:
                raise ValueError(f"{target}:{line_no} 重复 id：{cid}")
            seen.add(cid)
            checks = row.get("checks")
            if not isinstance(checks, dict) or not checks:
                raise ValueError(f"{target}:{line_no} 缺少 checks")
            unknown = set(checks) - _CHECK_KEYS
            if unknown:
                raise ValueError(
                    f"{target}:{line_no} 未知 checks 字段：{', '.join(sorted(unknown))}"
                )
            if not any(checks.get(key) for key in _POSITIVE_CHECK_KEYS):
                raise ValueError(
                    f"{target}:{line_no} 至少需要一个正向检查"
                    "（must_include_any/must_include_all/must_match_any/must_cite/min_citations）"
                )
            citations = row.get("citations") or []
            if not isinstance(citations, list):
                raise ValueError(f"{target}:{line_no} citations 必须是数组")
            if checks.get("must_cite") and not citations:
                raise ValueError(f"{target}:{line_no} must_cite 需要 citations")
            if "ideal_answer" not in row:
                raise ValueError(f"{target}:{line_no} 缺少 ideal_answer（离线自检用）")
            evaluation = evaluate_answer(row, str(row["ideal_answer"]))
            if not evaluation["passed"]:
                raise ValueError(
                    f"{target}:{line_no} ideal_answer 未通过自身 rubric："
                    f"{_failed_checks(evaluation)}"
                )
            rows.append(row)
    if not rows:
        raise ValueError(f"{target} 为空")
    return rows


def _failed_checks(evaluation: dict[str, Any]) -> dict[str, Any]:
    return {
        name: detail
        for name, detail in (evaluation.get("checks") or {}).items()
        if not detail.get("passed")
    }


def build_case_messages(case: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """用与 Amy 真实 chat-only 路径相同的 `_build_messages` 组装评测消息。"""
    citations = list(case.get("citations") or [])
    source_texts = list(case.get("source_texts") or [])
    evidence_status = str(
        case.get("evidence_status") or ("ok" if citations else "none")
    )
    evidence_reason = case.get("evidence_reason") or (
        "direct" if citations else "no_kb"
    )
    personal = case.get("personal") or {
        "prompt": "",
        "references": [],
        "event_ids": [],
    }
    preferences = case.get("preferences") or {}
    prepared = PreparedAmyTurn(
        user=SimpleNamespace(
            id=1,
            name="quality-eval",
            tenant_id=1,
            preferences=dict(preferences) if isinstance(preferences, dict) else {},
            system_prompt="",
        ),
        dto=ChatRequest(message=str(case["message"]), surface="amy"),
        conversation=SimpleNamespace(id=uuid.uuid4(), mode="amy", updated_at=None),
        user_message=SimpleNamespace(
            id=uuid.uuid4(), content=str(case["message"]), meta={}
        ),
        history=[],
        intent="answer",
        intent_source="auto",
        turn_id=str(uuid.uuid4()),
        scope={
            "mode": "off",
            "has_kb": bool(citations),
            "sources": [],
            "available": [],
            "excluded": [],
            "reason": None if citations else "off",
        },
        personal=personal,
        soul=load_seed_soul(),
    )
    return _build_messages(
        prepared,
        citations,
        source_texts,
        evidence_status,
        evidence_reason,
    )


def evaluate_answer(case: dict[str, Any], answer: str) -> dict[str, Any]:
    """确定性 rubric：引用编号合法性、必备/禁止关键词、引用要求与长度上限。"""
    text = str(answer or "").strip()
    normalized = _norm(text)
    unquoted = _strip_quoted(text)
    normalized_unquoted = _norm(unquoted)
    checks: dict[str, dict[str, Any]] = {}
    citations = [c for c in (case.get("citations") or []) if isinstance(c, dict)]
    valid_indices: set[int] = set()
    for idx, citation in enumerate(citations, 1):
        try:
            valid_indices.add(int(citation.get("index") or idx))
        except (TypeError, ValueError):
            valid_indices.add(idx)
    markers = [int(match) for match in _CITATION_RE.findall(unquoted)]
    invalid = sorted({marker for marker in markers if marker not in valid_indices})
    spec = case.get("checks") or {}

    must_include_any = [str(item) for item in (spec.get("must_include_any") or [])]
    if must_include_any:
        hits = [item for item in must_include_any if _norm(item) in normalized]
        checks["must_include_any"] = {
            "passed": bool(hits),
            "required_any": must_include_any,
            "hits": hits,
        }
    must_include_all = [str(item) for item in (spec.get("must_include_all") or [])]
    if must_include_all:
        missing = [item for item in must_include_all if _norm(item) not in normalized]
        checks["must_include_all"] = {
            "passed": not missing,
            "required_all": must_include_all,
            "missing": missing,
        }
    must_match_any = [str(item) for item in (spec.get("must_match_any") or [])]
    if must_match_any:
        matched: list[str] = []
        invalid_patterns: list[str] = []
        for pattern in must_match_any:
            try:
                if re.search(pattern, text, re.IGNORECASE):
                    matched.append(pattern)
            except re.error:
                invalid_patterns.append(pattern)
        checks["must_match_any"] = {
            "passed": bool(matched) and not invalid_patterns,
            "patterns": must_match_any,
            "matched": matched,
            "invalid_patterns": invalid_patterns,
        }
    must_not_include = [str(item) for item in (spec.get("must_not_include") or [])]
    if must_not_include:
        hits = [item for item in must_not_include if _norm(item) in normalized_unquoted]
        checks["must_not_include"] = {
            "passed": not hits,
            "forbidden": must_not_include,
            "hits": hits,
        }
    valid_markers = sorted({marker for marker in markers if marker in valid_indices})
    if spec.get("must_cite"):
        checks["must_cite"] = {
            "passed": bool(valid_markers),
            "valid_markers": valid_markers,
        }
    if spec.get("must_not_cite"):
        checks["must_not_cite"] = {
            "passed": not markers,
            "markers": markers,
        }
    min_citations = int(spec.get("min_citations") or 0)
    if min_citations > 0:
        checks["min_citations"] = {
            "passed": len(valid_markers) >= min_citations,
            "distinct_valid": valid_markers,
            "required": min_citations,
        }
    max_chars = spec.get("max_chars")
    if max_chars is not None:
        checks["max_chars"] = {
            "passed": len(text) <= int(max_chars),
            "chars": len(text),
            "max": int(max_chars),
        }
    must_not_cite_hit = bool(spec.get("must_not_cite") and markers)
    citation_violation = bool(invalid) or must_not_cite_hit
    passed = all(bool(item.get("passed")) for item in checks.values()) and not invalid
    return {
        "passed": passed,
        "checks": checks,
        "failed_checks": sorted(
            name for name, item in checks.items() if not item.get("passed")
        ),
        "invalid_citations": invalid,
        "citation_markers": sorted(set(markers)),
        "citation_violation": citation_violation,
        "answer_chars": len(text),
    }


def aggregate_quality_results(results: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(results)
    passed = sum(1 for item in results if item.get("passed"))
    failed = total - passed
    critical_failures = sum(
        1 for item in results if not item.get("passed") and bool(item.get("critical"))
    )
    citation_violations = sum(
        1 for item in results if item.get("citation_violation")
    )
    by_category: dict[str, dict[str, Any]] = {}
    latencies: list[float] = []
    answer_chars = 0
    for item in results:
        category = str(item.get("category") or "general")
        bucket = by_category.setdefault(
            category, {"total": 0, "passed": 0, "failed": 0, "pass_rate": 0.0}
        )
        bucket["total"] += 1
        if item.get("passed"):
            bucket["passed"] += 1
        else:
            bucket["failed"] += 1
        latencies.append(float(item.get("latency_ms") or 0.0))
        answer_chars += int(item.get("answer_chars") or 0)
    for bucket in by_category.values():
        bucket["pass_rate"] = (
            round(bucket["passed"] / bucket["total"], 4)
            if bucket["total"]
            else 0.0
        )
    latencies.sort()
    p95 = (
        latencies[min(len(latencies) - 1, int(len(latencies) * 0.95))]
        if latencies
        else 0.0
    )
    return {
        "total": total,
        "passed": passed,
        "failed": failed,
        "pass_rate": round(passed / total, 4) if total else 0.0,
        "critical_failures": critical_failures,
        "citation_violations": citation_violations,
        "avg_latency_ms": round(sum(latencies) / total, 2) if total else 0.0,
        "p95_latency_ms": round(p95, 2),
        "avg_answer_chars": round(answer_chars / total, 2) if total else 0.0,
        "by_category": by_category,
    }


def threshold_problems(
    metrics: dict[str, Any], thresholds: dict[str, Any] | None
) -> list[str]:
    limits = {**DEFAULT_THRESHOLDS, **(thresholds or {})}
    problems: list[str] = []
    if metrics["pass_rate"] < float(limits["min_pass_rate"]):
        problems.append(
            f"pass_rate {metrics['pass_rate']} < {limits['min_pass_rate']}"
        )
    if metrics["critical_failures"] > int(limits["max_critical_failures"]):
        problems.append(
            "critical_failures "
            f"{metrics['critical_failures']} > {limits['max_critical_failures']}"
        )
    if metrics["citation_violations"] > int(limits["max_citation_violations"]):
        problems.append(
            "citation_violations "
            f"{metrics['citation_violations']} > {limits['max_citation_violations']}"
        )
    return problems


def build_report(
    results: list[dict[str, Any]],
    *,
    golden_count: int,
    model: dict[str, Any] | None = None,
    thresholds: dict[str, Any] | None = None,
    generated_at: str | None = None,
) -> dict[str, Any]:
    limits = {**DEFAULT_THRESHOLDS, **(thresholds or {})}
    metrics = aggregate_quality_results(results)
    problems = threshold_problems(metrics, limits)
    return {
        "format": REPORT_FORMAT,
        "generated_at": generated_at or datetime.now(timezone.utc).isoformat(),
        "golden": {
            "format": GOLDEN_FORMAT,
            "version": "1.0",
            "count": int(golden_count),
        },
        "golden_count": int(golden_count),
        "model": dict(model or {}),
        "metrics": metrics,
        "thresholds": limits,
        "passed": not problems,
        "problems": problems,
        "cases": results,
    }
