"""Isla Turn 级本地指标：只写允许的结构化字段，不写消息正文、密钥或来源全文。"""

from __future__ import annotations

import json
import os
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from src.config import BACKEND_ROOT
from src.middleware.logger import config_logger

_ALLOWED_FIELDS = {
    "user_id",
    "conversation_id",
    "turn_id",
    "task_id",
    "intent",
    "intent_source",
    "scope_mode",
    "source_count",
    "excluded_count",
    "retrieval_strategy",
    "retrieval_rounds",
    "retrieval_ms",
    "retrieved_count",
    "cited_count",
    "citation_requested",
    "degraded",
    "evidence_status",
    "error_code",
    "outcome",
    "latency_ms",
    "index",
    "detail",
}


def metrics_path() -> Path:
    configured = os.environ.get("AMETRINE_ISLA_METRICS_FILE")
    return Path(configured).expanduser() if configured else Path(BACKEND_ROOT) / "isla_metrics.jsonl"


def record_metric(event: str, **fields) -> None:
    row = {"ts": datetime.now(timezone.utc).isoformat(), "event": str(event)[:64]}
    for key, value in fields.items():
        if key not in _ALLOWED_FIELDS:
            continue
        if isinstance(value, (str, int, float, bool)) or value is None:
            row[key] = value
        elif isinstance(value, (list, tuple, dict)):
            row[key] = value
    try:
        path = metrics_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    except Exception as exc:  # noqa: BLE001 指标失败不能影响主流程
        config_logger.warning("isla metric write failed (%s): %s", event, type(exc).__name__)


def summarize_metrics(path: str | Path | None = None) -> dict:
    target = Path(path) if path else metrics_path()
    totals = {
        "events": 0,
        "turns": 0,
        "errors": 0,
        "citation_opens": 0,
        "task_confirmed": 0,
        "task_cancelled": 0,
        "memory_confirmed": 0,
        "intent_overrides": 0,
        "scope_changes": 0,
        "latency_ms_sum": 0,
        "retrieval_ms_sum": 0,
        "retrieval_rounds_sum": 0,
    }
    by_event: Counter[str] = Counter()
    by_intent: Counter[str] = Counter()
    by_error: Counter[str] = Counter()
    if not target.exists():
        return {**totals, "by_event": {}, "by_intent": {}, "by_error": {}}
    with target.open(encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            totals["events"] += 1
            event = str(row.get("event") or "")
            by_event[event] += 1
            if event == "turn":
                totals["turns"] += 1
                if row.get("error_code"):
                    totals["errors"] += 1
                    by_error[str(row["error_code"])] += 1
                if row.get("intent"):
                    by_intent[str(row["intent"])] += 1
                totals["latency_ms_sum"] += int(row.get("latency_ms") or 0)
                totals["retrieval_ms_sum"] += int(row.get("retrieval_ms") or 0)
                totals["retrieval_rounds_sum"] += int(row.get("retrieval_rounds") or 0)
            elif event == "citation_open":
                totals["citation_opens"] += 1
            elif event == "task_confirmed":
                totals["task_confirmed"] += 1
            elif event == "task_cancelled":
                totals["task_cancelled"] += 1
            elif event == "memory_confirmed":
                totals["memory_confirmed"] += 1
            elif event == "intent_overridden":
                totals["intent_overrides"] += 1
            elif event == "scope_changed":
                totals["scope_changes"] += 1
    return {
        **totals,
        "by_event": dict(by_event),
        "by_intent": dict(by_intent),
        "by_error": dict(by_error),
    }
