"""PA 数据中台：脱敏导出/回放。

只导出引用、摘要、hash、用量与结构化的 task spec/report/evidence；不导出
task.context_text（可能包含个人原文）、原始 prompt、密钥或凭据值。
"""

from __future__ import annotations

import json
import re
from typing import Any

USAGE_TOKEN_KEYS = {
    "inputtokens",
    "outputtokens",
    "totaltokens",
    "cachereadtokens",
    "cachewritetokens",
    "reasoningtokens",
    "input_tokens",
    "output_tokens",
    "total_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "reasoning_tokens",
}
SENSITIVE_KEY_RE = re.compile(
    r"(token|secret|password|passwd|authorization|cookie|api[_-]?key|credential|private[_-]?key)",
    re.IGNORECASE,
)
SENSITIVE_VALUE_RES = (
    (re.compile(r"ametrine-build-[A-Za-z0-9_\-]+"), "[REDACTED]"),
    (re.compile(r"Bearer\s+[A-Za-z0-9._\-]+", re.IGNORECASE), "Bearer [REDACTED]"),
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}\b"), "[REDACTED]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"), "[REDACTED]"),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"), "[REDACTED]"),
    (
        re.compile(
            r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"
        ),
        "[REDACTED]",
    ),
    (
        re.compile(
            r"(?i)\b(?:password|passwd|secret|api[_-]?key|access[_-]?token)\s*[:=]\s*\S+"
        ),
        "[REDACTED]",
    ),
)


def redact(value: Any, *, key: str | None = None) -> Any:
    if (
        key is not None
        and key.lower() not in USAGE_TOKEN_KEYS
        and SENSITIVE_KEY_RE.search(key)
    ):
        return "[REDACTED]"
    if isinstance(value, dict):
        return {str(k): redact(v, key=str(k)) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(item) for item in value]
    if isinstance(value, str):
        text = value
        for pattern, replacement in SENSITIVE_VALUE_RES:
            text = pattern.sub(replacement, text)
        return text
    return value


def parse_export_records(text: str) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        parsed = json.loads(line)
        if not isinstance(parsed, dict) or "type" not in parsed:
            raise ValueError("导出 JSONL 每行必须是带 type 的对象")
        records.append(parsed)
    return records


def replay_summary(text: str) -> dict[str, Any]:
    records = parse_export_records(text)
    task = next((r for r in records if r.get("type") == "task"), None)
    if task is None:
        raise ValueError("导出缺少 task 记录")
    reports = [r for r in records if r.get("type") == "report"]
    evidence = [r for r in records if r.get("type") == "evidence"]
    attentions = [r for r in records if r.get("type") == "attention"]
    return {
        "task_id": (task.get("spec") or {}).get("id"),
        "title": (task.get("spec") or {}).get("title"),
        "report_count": len(reports),
        "latest_report_state": reports[-1].get("report", {}).get("state") if reports else None,
        "evidence_count": len(evidence),
        "attention_count": len(attentions),
        "evidence_hashes": [e.get("evidence", {}).get("hash") for e in evidence if e.get("evidence", {}).get("hash")],
        "records": len(records),
    }
