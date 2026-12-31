"""Typed memory core helpers: types, spaces, states, evidence validation, scoring.

Pure, deterministic functions only. Database projection lives in projection.py;
extraction/maintenance/retrieval modules build on these definitions.
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

from src.context_taint import (
    TRUST_LEVELS,
    TRUST_RANK,
    normalize_trust_level,
)

MEMORY_TYPES = (
    "profile",
    "preference",
    "fact",
    "decision",
    "commitment",
    "lesson",
    "pattern",
    "relationship",
    "episode",
    "boundary",
    "ritual",
    "promise",
)
STATUSES = (
    "candidate",
    "active",
    "contested",
    "superseded",
    "archived",
    "expired",
    "retracted",
    "withheld",
    "rejected",
)
REVIEW_STATUSES = ("pending", "auto_accepted", "confirmed", "rejected")
ORIGINS = ("user_stated", "user_confirmed", "corrected", "inferred", "imported", "system")
SIGNALS = ("helpful", "stale", "wrong", "corrected")
DEFAULT_SPACE = "user_core"
DEFAULT_COMPANION_SPACE = "relationship:amy"


def memory_spaces_for_companion(companion_id: str | None = "amy") -> tuple[str, ...]:
    """Visible memory spaces for a companion context (None = non-companion user_core only)."""
    if companion_id is None:
        return (DEFAULT_SPACE,)
    clean = str(companion_id).strip() or "amy"
    return (DEFAULT_SPACE, f"relationship:{clean}")
_SPACE_RE = re.compile(r"^(user_core|relationship:[A-Za-z0-9_-]{1,64}|workspace:\d+|project:\d+)$")

DECAY_DAYS = {
    "profile": 365.0,
    "preference": 180.0,
    "relationship": 365.0,
    "boundary": 365.0,
    "decision": 180.0,
    "lesson": 90.0,
    "ritual": 180.0,
    "promise": 90.0,
    "commitment": 90.0,
    "fact": 30.0,
    "pattern": 120.0,
    "episode": 30.0,
}

TYPE_IMPORTANCE = {
    "profile": 0.9,
    "relationship": 0.9,
    "boundary": 0.95,
    "preference": 0.8,
    "decision": 0.8,
    "commitment": 0.8,
    "promise": 0.8,
    "ritual": 0.75,
    "lesson": 0.7,
    "pattern": 0.7,
    "fact": 0.55,
    "episode": 0.65,
}

PROTECTED_ORIGINS = frozenset({"user_stated", "user_confirmed", "corrected"})
EXTERNAL_SOURCE_KINDS = frozenset(
    {"web", "url", "file", "tool", "connector", "external", "imported", "third_party"}
)

_CREDENTIAL_PATTERNS = (
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\bA(?:KIA|SIA)[0-9A-Z]{16}\b"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),
    re.compile(r"(?i)\b(?:password|passwd|secret|api[_ -]?key|access[_ -]?token)\s*[:=]\s*\S{4,}"),
    re.compile(r"(?:密码|口令|密钥|私钥|令牌|验证码|api\s*key)\s*(?:是|为|[:：=])\s*\S{4,}", re.IGNORECASE),
    re.compile(r"\b(?:\d[ -]*?){13,19}\b"),
)


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def ensure_aware(value: datetime | str | None) -> datetime | None:
    if value is None or value == "":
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


def normalize_type(value: str | None) -> str:
    name = (value or "").strip().lower()
    if name not in MEMORY_TYPES:
        raise ValueError(f"不支持的记忆类型：{value or '(空)'}")
    return name


def normalize_space(value: str | None) -> str:
    space = (value or DEFAULT_SPACE).strip()
    if not _SPACE_RE.match(space):
        raise ValueError(f"不支持的记忆空间：{space or '(空)'}")
    return space


def normalize_origin(value: str | None) -> str:
    origin = (value or "inferred").strip().lower()
    if origin not in ORIGINS:
        raise ValueError(f"不支持的记忆来源：{value or '(空)'}")
    return origin


def classify_trust(
    origin: str | None, evidence: Iterable[dict[str, Any]] | None = None
) -> tuple[str, bool]:
    """按来源与证据分类信任级别与污染标记；外部/导入/已污染内容 fail-closed。"""
    origin_name = str(origin or "inferred").strip().lower()
    entries = [entry for entry in (evidence or []) if isinstance(entry, dict)]
    external = any(
        str(entry.get("source_kind") or entry.get("kind") or "").strip().lower()
        in EXTERNAL_SOURCE_KINDS
        for entry in entries
    )
    if external or origin_name == "imported":
        return "untrusted", True
    evidence_levels: list[str] = []
    for entry in entries:
        if bool(entry.get("tainted")):
            return "untrusted", True
        raw_level = entry.get("trust_level")
        if raw_level not in (None, ""):
            level = normalize_trust_level(raw_level, default="untrusted")
            if level == "untrusted":
                return "untrusted", True
            evidence_levels.append(level)
    if origin_name in PROTECTED_ORIGINS:
        if "caution" in evidence_levels:
            return "caution", False
        return "trusted", False
    return "caution", False


def is_admitted_trust(trust_level: str | None, tainted: bool | None) -> bool:
    """注入准入：只有非 untrusted 且未污染的记忆可以进入个人上下文。"""
    return trust_level != "untrusted" and not bool(tainted)


def normalize_review_status(value: str | None) -> str:
    name = (value or "pending").strip().lower()
    if name not in REVIEW_STATUSES:
        raise ValueError(f"不支持的审阅状态：{value or '(空)'}")
    return name


def normalize_status(value: str | None) -> str:
    name = (value or "candidate").strip().lower()
    if name not in STATUSES:
        raise ValueError(f"不支持的记忆状态：{value or '(空)'}")
    return name


def decay_class_for(memory_type: str) -> str:
    return memory_type if memory_type in DECAY_DAYS else "fact"


def clamp(value: Any, default: float = 0.5) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return max(0.0, min(1.0, number))


def looks_like_credential(text: str | None) -> bool:
    body = text or ""
    return any(pattern.search(body) for pattern in _CREDENTIAL_PATTERNS)


def content_hash(*, text: str, memory_type: str, space: str, entity_key: str | None = None) -> str:
    payload = "\x1f".join(
        [str(text or "").strip(), memory_type or "", space or "", entity_key or ""]
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def normalized_text_hash(text: str | None) -> str:
    """Text-only digest used to suppress erased content across type/entity variants."""
    clean = " ".join(str(text or "").split())
    return hashlib.sha256(clean.encode("utf-8")).hexdigest()


def item_id_for(*, tenant_id: int, content_hash_value: str, salt: str = "") -> str:
    raw = f"{tenant_id}:{content_hash_value}:{salt}".encode("utf-8")
    return "mem-" + hashlib.sha1(raw).hexdigest()[:24]


def normalize_evidence(raw: Any) -> list[dict[str, Any]]:
    """Require at least one concrete, non-empty evidence entry.

    Evidence entries are intentionally small JSON objects: source_kind/source_id,
    optional quote/quote_hash, conversation/message/task/report ids.
    """
    items = raw if isinstance(raw, list) else []
    out: list[dict[str, Any]] = []
    for entry in items:
        if not isinstance(entry, dict):
            continue
        kind = str(entry.get("source_kind") or entry.get("kind") or "unknown").strip()
        source_id = str(
            entry.get("source_id")
            or entry.get("event_id")
            or entry.get("message_id")
            or entry.get("task_id")
            or ""
        ).strip()
        quote = str(entry.get("quote") or entry.get("excerpt") or "").strip()
        if not kind and not source_id and not quote:
            continue
        clean = {
            "source_kind": kind[:24] or "unknown",
            "source_id": source_id[:160],
            "quote": quote[:1000],
            "quote_hash": str(entry.get("quote_hash") or "").strip()[:64],
        }
        for key in ("event_id", "conversation_id", "message_id", "task_id", "report_id", "attention_id", "actor", "role"):
            value = entry.get(key)
            if value is not None and str(value).strip():
                clean[key] = str(value).strip()[:160]
        raw_tainted = bool(entry.get("tainted"))
        raw_level = entry.get("trust_level")
        if raw_tainted or raw_level not in (None, ""):
            level = normalize_trust_level(raw_level, default="untrusted")
            if raw_tainted or level == "untrusted":
                clean["trust_level"] = "untrusted"
                clean["tainted"] = True
            else:
                clean["trust_level"] = level
                clean["tainted"] = False
        if not source_id and quote:
            clean["source_id"] = "quote:" + hashlib.sha256(quote.encode("utf-8")).hexdigest()[:16]
        if not clean["quote_hash"] and quote:
            clean["quote_hash"] = hashlib.sha256(quote.encode("utf-8")).hexdigest()
        if clean["source_id"] or clean["quote"]:
            out.append(clean)
        if len(out) >= 12:
            break
    return out


def validate_evidence_against_sources(
    evidence: list[dict[str, Any]], sources: Iterable[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Keep evidence entries whose source id or quote actually exists in source context.

    For explicit user writes we pass the ledger row as source; for background
    extraction we pass the conversation/task snippets that were visible to the
    extractor. This is the code-level "无证据不落盘" gate.
    """
    source_list = [s for s in sources if isinstance(s, dict)]

    def norm(value: Any) -> str:
        return " ".join(str(value or "").split())

    def _trust_meta(source: dict[str, Any]) -> tuple[str, bool] | None:
        if "trust_level" not in source and "tainted" not in source:
            return None
        level = normalize_trust_level(source.get("trust_level"), default="caution")
        tainted = bool(source.get("tainted")) or level == "untrusted"
        if tainted:
            return "untrusted", True
        return level, False

    def _worse(current: tuple[str, bool] | None, incoming: tuple[str, bool]) -> tuple[str, bool]:
        if current is None:
            return incoming
        rank = max(TRUST_RANK[current[0]], TRUST_RANK[incoming[0]])
        level = next(name for name, value in TRUST_RANK.items() if value == rank)
        tainted = current[1] or incoming[1] or level == "untrusted"
        if tainted:
            return "untrusted", True
        return level, False

    def _apply_trust(entry: dict[str, Any], matched_sources: list[dict[str, Any]]) -> None:
        combined: tuple[str, bool] | None = None
        if "trust_level" in entry or "tainted" in entry:
            combined = _trust_meta(entry)
        for src in matched_sources:
            meta = _trust_meta(src)
            if meta is not None:
                combined = _worse(combined, meta)
        if combined is None:
            return
        level, tainted = combined
        if tainted or level == "untrusted":
            entry["trust_level"] = "untrusted"
            entry["tainted"] = True
        elif level == "caution":
            entry["trust_level"] = "caution"
            entry["tainted"] = False
        else:
            entry["trust_level"] = "trusted"
            entry["tainted"] = False

    by_id: dict[str, dict[str, Any]] = {}
    for source in source_list:
        for key in ("source_id", "event_id", "message_id", "task_id", "report_id", "attention_id", "id"):
            value = source.get(key)
            if value is not None and str(value):
                by_id[str(value)] = source
    validated: list[dict[str, Any]] = []
    for entry in evidence:
        if not isinstance(entry, dict):
            continue
        sid = str(entry.get("source_id") or entry.get("event_id") or "").strip()
        quote = norm(entry.get("quote"))
        matched = False
        matched_sources: list[dict[str, Any]] = []
        if sid and sid in by_id:
            src = by_id[sid]
            src_text = norm(" ".join(
                str(src.get(k) or "") for k in (
                    "text", "content", "summary", "goal", "title", "human_action"
                )
            ))
            if not quote or quote in src_text or src_text in quote:
                matched = True
                matched_sources.append(src)
        if quote:
            for src in source_list:
                src_text = norm(" ".join(
                    str(src.get(k) or "") for k in (
                        "text", "content", "summary", "goal", "title", "human_action"
                    )
                ))
                if src_text and quote in src_text:
                    if not matched:
                        matched = True
                        if not sid:
                            entry["source_id"] = next(
                                (
                                    str(src.get(k))
                                    for k in ("source_id", "event_id", "message_id", "task_id", "report_id", "attention_id", "id")
                                    if src.get(k) is not None and str(src.get(k))
                                ),
                                "",
                            )
                    if src not in matched_sources:
                        matched_sources.append(src)
        if matched:
            _apply_trust(entry, matched_sources)
            validated.append(entry)
    return validated


def decay_factor(decay_class: str, last_used_at: datetime | None, created_at: datetime | None, now: datetime | None = None) -> float:
    now = ensure_aware(now) or now_utc()
    anchor = ensure_aware(last_used_at) or ensure_aware(created_at)
    if anchor is None:
        return 1.0
    age_days = max(0.0, (now - anchor).total_seconds() / 86400.0)
    span = max(1.0, float(DECAY_DAYS.get(decay_class, 30.0)))
    # Half-life style deterministic decay; old but useful memories retain a floor
    # for ranking unless maintenance explicitly archives them.
    return max(0.05, 0.5 ** (age_days / span))


def terms(text: str) -> set[str]:
    lower = (text or "").lower()
    ascii_terms = set(re.findall(r"[a-z0-9_]{2,}", lower))
    han = "".join(re.findall(r"[\u4e00-\u9fff]", lower))
    if len(han) == 1:
        ascii_terms.add(han)
    elif han:
        ascii_terms.update(han[i:i + 2] for i in range(len(han) - 1))
    return ascii_terms


def query_intent(query: str) -> str:
    text = (query or "").lower()
    if re.search(r"(什么时候|何时|哪天|昨天|上周|去年|最近|以前|when|yesterday|last week|ago)", text):
        return "temporal"
    if re.search(r"(喜欢|偏好|习惯|讨厌|prefer|like|favorite|habit|dislike)", text):
        return "preference"
    if re.search(r"(怎么做|如何|步骤|流程|方法|how to|steps|workflow)", text):
        return "procedural"
    return "general"


def score_item(item: dict[str, Any], query: str, now: datetime | None = None) -> float:
    """Deterministic retrieval score for a projected memory item."""
    now = ensure_aware(now) or now_utc()
    q_terms = terms(query)
    text = str(item.get("text") or "") + " " + str(item.get("title") or "") + " " + str(item.get("summary") or "")
    i_terms = terms(text)
    overlap = len(q_terms & i_terms) / max(1.0, float(len(q_terms))) if q_terms else 0.0
    exact = 1.0 if query.strip() and query.strip().lower() in text.lower() else 0.0
    memory_type = str(item.get("memory_type") or "fact")
    type_weight = TYPE_IMPORTANCE.get(memory_type, 0.55)
    confidence = clamp(item.get("confidence"), 0.5)
    importance = clamp(item.get("importance"), type_weight)
    decay = decay_factor(
        str(item.get("decay_class") or decay_class_for(memory_type)),
        item.get("last_used_at"),
        item.get("created_at"),
        now,
    )
    feedback = min(0.15, 0.02 * int(item.get("cited_count") or 0))
    intent = query_intent(query)
    boost = 0.0
    if intent == "temporal" and memory_type in ("episode", "fact", "decision", "promise"):
        boost += 0.08
    elif intent == "preference" and memory_type in ("preference", "profile", "boundary"):
        boost += 0.12
    elif intent == "procedural" and memory_type in ("lesson", "pattern", "decision"):
        boost += 0.12
    if item.get("pinned"):
        boost += 0.2
    if item.get("certified"):
        boost += 0.1
    if memory_type in ("episode", "relationship") and intent == "general":
        boost += 0.04
    return round(
        0.42 * overlap
        + 0.16 * exact
        + 0.14 * type_weight
        + 0.08 * importance
        + 0.08 * confidence
        + 0.12 * decay
        + feedback
        + boost,
        6,
    )


def score_digest_item(item: dict[str, Any]) -> float:
    memory_type = str(item.get("memory_type") or "fact")
    score = TYPE_IMPORTANCE.get(memory_type, 0.5)
    if item.get("pinned"):
        score += 0.4
    if item.get("certified"):
        score += 0.2
    score += 0.15 * clamp(item.get("importance"), 0.5)
    score += 0.08 * clamp(item.get("confidence"), 0.5)
    return round(score, 4)


def auto_accept_deadline(now: datetime | None = None, hours: int = 72) -> datetime:
    base = ensure_aware(now) or now_utc()
    return base + timedelta(hours=max(0, int(hours)))


def item_status_blocks_retrieval(status: str | None) -> bool:
    return (status or "candidate") not in ("active",)


def serialize_evidence_public(evidence: Any) -> list[dict[str, Any]]:
    out = []
    for entry in evidence or []:
        if not isinstance(entry, dict):
            continue
        clean = {
            "source_kind": entry.get("source_kind") or "unknown",
            "source_id": entry.get("source_id") or "",
            "quote": str(entry.get("quote") or "")[:240],
            "quote_hash": entry.get("quote_hash") or "",
        }
        for key in ("conversation_id", "message_id", "task_id", "report_id", "attention_id"):
            if entry.get(key):
                clean[key] = entry[key]
        out.append(clean)
    return out
