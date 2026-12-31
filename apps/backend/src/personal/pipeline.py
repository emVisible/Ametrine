"""Memory extraction pipeline: explicit commands, prefilter, structured extraction, policy gate."""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from typing import Any, Callable, Iterable
from uuid import uuid4

import anyio
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.models import PersonalMemoryItem, User

from .projection import MemoryProjection, item_to_dict
from .companions import DEFAULT_COMPANION_ID
from .typed import (
    DEFAULT_COMPANION_SPACE,
    DEFAULT_SPACE,
    EXTERNAL_SOURCE_KINDS,
    MEMORY_TYPES,
    PROTECTED_ORIGINS,
    content_hash,
    looks_like_credential,
    normalize_evidence,
    normalize_origin,
    normalize_space,
    normalize_type,
    normalized_text_hash,
    now_utc,
    terms,
    validate_evidence_against_sources,
)
from .retrieval import memory_digest, recall_v2

AUTO_ACCEPT_HOURS = int(os.environ.get("AMETRINE_MEMORY_AUTO_ACCEPT_HOURS", "72") or "72")
IDLE_SECONDS_DEFAULT = int(os.environ.get("AMETRINE_MEMORY_IDLE_SECONDS", "600") or "600")
MAX_EXTRACTION_SOURCES = 40
MAX_EXTRACTION_CHARS = 12000
USER_SOURCE_KINDS = frozenset(
    {"conversation", "message", "user", "ledger", "attention", "task_report", "report", "task"}
)
CRITICAL_INFERRED_TYPES = frozenset({"relationship", "boundary", "promise", "decision"})

_REMEMBER_RE = re.compile(
    r"^\s*(?:请|麻烦)?\s*(?:你|您)?\s*(?:帮我)?\s*(?:记住|记一下|记下|remember(?:\s+that)?)\s*[:：,，]?\s*(.+)$",
    re.IGNORECASE | re.DOTALL,
)
_FORGET_RE = re.compile(
    r"^\s*(?:请|麻烦)?\s*(?:你|您)?\s*(?:帮我)?\s*(?:忘掉|忘记|删除记忆|别记住|forget)\s*[:：,，]?\s*(.+)$",
    re.IGNORECASE | re.DOTALL,
)
_WITHHOLD_RE = re.compile(
    r"^\s*(?:请|麻烦)?\s*(?:你|您)?\s*(?:帮我)?\s*(?:别再提|别再提这件事|别提|别用|不要用|暂时别用|不要提|withhold)\s*[:：,，]?\s*(.+)$",
    re.IGNORECASE | re.DOTALL,
)
_CORRECT_RE = re.compile(
    r"^\s*(?:请|麻烦)?\s*(?:你|您)?\s*(?:帮我)?\s*(?:更正|纠正|改一下记忆|修正记忆|correct)\s*[:：,，]?\s*(.+)$",
    re.IGNORECASE | re.DOTALL,
)

_SIGNAL_PATTERNS = (
    r"记住|记一下|记下|remember",
    r"更正|纠正|其实|不对|不是[，,。\s]|说错|改口|correct",
    r"以后|今后|从今往后|默认|一律|一直|总是|再也别|别再|不要",
    r"喜欢|讨厌|不喜欢|习惯|偏好|爱吃|不吃|过敏|prefer|dislike|favorite|habit|allerg",
    r"我(?:叫|是|住在?|在.{1,20}工作|的.{1,12}是|今年|生日|有.{0,8}(?:孩子|猫|狗|家人))",
    r"决定|定了|就这么|拍板|选择|采用|改用|放弃|decide",
    r"答应|承诺|约好|约定|记得提醒|别忘了|promise|commit",
    r"我们|第一次|认识|在一起|纪念日|生日|周年|relationship|anniversary",
    r"边界|底线|不能提|不想聊|别问|敏感|boundary",
    r"重要|要记住|有用|下次",
)
_SIGNAL_RE = re.compile("|".join(f"(?:{p})" for p in _SIGNAL_PATTERNS), re.IGNORECASE)
_CASUAL_RE = re.compile(
    r"^\s*(?:hi|hello|hey|你好|您好|嗨|哈喽|谢谢|多谢|好的|嗯|哦|ok|okay|thanks|thank you)[\s!！。,.，~～]*$",
    re.IGNORECASE,
)


def parse_explicit_command(text: str | None) -> dict[str, str] | None:
    raw = (text or "").strip()
    if not raw:
        return None
    for action, pattern in (
        ("remember", _REMEMBER_RE),
        ("correct", _CORRECT_RE),
        ("withhold", _WITHHOLD_RE),
        ("forget", _FORGET_RE),
    ):
        match = pattern.match(raw)
        if match:
            content = " ".join(match.group(1).split()).strip()
            if content:
                return {"action": action, "content": content}
    return None


def guess_memory_type(text: str) -> str:
    body = (text or "").strip()
    if re.search(r"我们|第一次|在一起|纪念日|周年|认识", body):
        return "relationship"
    if re.search(r"别问|不能提|不想聊|不要再提|底线|不要用", body):
        return "boundary"
    if re.search(r"答应|承诺|约定|记得提醒|别忘了", body):
        return "promise"
    if re.search(r"决定|定了|就这么|以后就按|拍板", body):
        return "decision"
    if re.search(r"喜欢|讨厌|不喜欢|习惯|偏好|爱吃|不吃|过敏|更想|希望", body):
        return "preference"
    if re.search(r"生日|周年|每周|每天|每月|叫我|称呼", body):
        return "ritual" if re.search(r"每周|每天|每月|纪念日", body) else "profile"
    if re.search(r"我叫|我是|我住|我在.{1,20}工作|我的.{1,12}是|今年|有.{0,8}(孩子|猫|狗)", body):
        return "profile"
    return "fact"


def guess_space(
    memory_type: str, text: str = "", companion_id: str | None = DEFAULT_COMPANION_ID
) -> str:
    if companion_id is None:
        return DEFAULT_SPACE
    space = f"relationship:{companion_id}"
    if memory_type in ("relationship", "episode", "ritual"):
        return space
    if memory_type in ("promise", "commitment") and re.search(r"我们|你答应|答应我|约好", text or ""):
        return space
    return DEFAULT_SPACE


def _source_text(source: dict[str, Any]) -> str:
    for key in ("text", "content", "summary", "goal", "title", "human_action"):
        value = source.get(key)
        if value:
            return " ".join(str(value).split())
    return ""


def _source_id(source: dict[str, Any]) -> str:
    for key in ("source_id", "event_id", "message_id", "task_id", "report_id", "attention_id", "id"):
        value = source.get(key)
        if value is not None and str(value).strip():
            return str(value).strip()
    return ""


def _source_kind(source: dict[str, Any]) -> str:
    return str(source.get("source_kind") or source.get("kind") or "message")[:24]


def prefilter(sources: Iterable[dict[str, Any]]) -> tuple[bool, list[str]]:
    """Cheap deterministic signal gate; no LLM when nothing worth remembering."""
    reasons: list[str] = []
    for source in sources:
        text = _source_text(source)
        if not text or _CASUAL_RE.match(text):
            continue
        # Task reports are always valuable for AAR-lite even without keywords.
        if _source_kind(source) in ("task_report", "report", "attention"):
            reasons.append("task_event")
            continue
        for pattern in _SIGNAL_PATTERNS:
            if re.search(pattern, text, re.IGNORECASE):
                reasons.append(pattern[:24])
                break
    return bool(reasons), reasons


def rule_extract(
    sources: Iterable[dict[str, Any]], companion_id: str | None = DEFAULT_COMPANION_ID
) -> list[dict[str, Any]]:
    """Deterministic fallback extraction for crisp first-person statements."""
    out: list[dict[str, Any]] = []
    for source in sources:
        text = _source_text(source)
        if not text:
            continue
        if _source_kind(source) in ("task_report", "report", "attention"):
            # Task outcome lesson candidate if it looks like a reusable lesson.
            m = re.search(r"(?:教训|经验|以后|下次|避免|注意|lesson|avoid|next time)[:：,，\s]*(.{4,160})", text, re.IGNORECASE)
            if m:
                content = " ".join(m.group(1).split())
                out.append(
                    {
                        "action": "add",
                        "memory_type": "lesson",
                        "space": DEFAULT_SPACE,
                        "text": content,
                        "evidence": [
                            {
                                "source_kind": _source_kind(source),
                                "source_id": _source_id(source),
                                "quote": content[:240],
                                "task_id": source.get("task_id"),
                                "report_id": source.get("report_id"),
                            }
                        ],
                        "confidence": 0.62,
                        "origin": "inferred",
                        "summary": content[:160],
                    }
                )
            continue
        if looks_like_credential(text):
            continue
        for sentence in re.split(r"[。！？!?\n]+", text):
            line = " ".join(sentence.split()).strip()
            if len(line) < 4 or len(line) > 300:
                continue
            if _CASUAL_RE.match(line) or parse_explicit_command(line):
                continue
            matched = False
            if re.search(r"^(?:其实|更正|纠正)?[，,\s]*(?:我|我的|我现在|我喜欢|我习惯|我讨厌|我不喜欢|我住在?|我在|我叫|我是|以后|今后|别|不要)", line):
                matched = bool(re.search(r"我|以后|今后|别|不要", line))
            if not matched:
                continue
            mtype = guess_memory_type(line)
            out.append(
                {
                    "action": "add",
                    "memory_type": mtype,
                    "space": guess_space(mtype, line, companion_id),
                    "text": line,
                    "entity_key": _entity_key_guess(line),
                    "evidence": [
                        {
                            "source_kind": _source_kind(source),
                            "source_id": _source_id(source),
                            "quote": line[:500],
                            "conversation_id": source.get("conversation_id"),
                            "message_id": source.get("message_id"),
                        }
                    ],
                    "confidence": 0.68,
                    "origin": (
                        "user_stated"
                        if _source_kind(source) in ("conversation", "message", "user")
                        and str(source.get("role") or "user").strip().lower()
                        not in ("assistant", "system", "tool")
                        else "inferred"
                    ),
                    "summary": line[:160],
                }
            )
    return out


def _entity_key_guess(text: str) -> str | None:
    body = text or ""
    if re.search(r"住在?|家安在|搬到|搬去|live in|moved to", body, re.IGNORECASE):
        return "user.location"
    if re.search(r"我叫|称呼我|叫我|name", body, re.IGNORECASE):
        return "user.name"
    if re.search(r"工作|职业|职位|job|occupation", body, re.IGNORECASE):
        return "user.occupation"
    if re.search(r"语言|简体|繁体|中文|英文|language", body, re.IGNORECASE):
        return "preference.language"
    return None


def _parse_llm_json(content: str) -> list[dict[str, Any]]:
    raw = (content or "").strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*", "", raw)
        raw = re.sub(r"\s*```$", "", raw)
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        start, end = raw.find("{"), raw.rfind("}")
        if start >= 0 and end > start:
            try:
                data = json.loads(raw[start:end + 1])
            except json.JSONDecodeError:
                return []
        else:
            return []
    candidates = data.get("candidates") if isinstance(data, dict) else None
    return [item for item in (candidates or []) if isinstance(item, dict)][:8]


def _llm_prompt(
    sources: list[dict[str, Any]],
    existing: list[dict[str, Any]],
    companion_id: str | None = DEFAULT_COMPANION_ID,
) -> str:
    blocks = []
    for source in sources[:MAX_EXTRACTION_SOURCES]:
        sid = _source_id(source)
        body = _source_text(source)[:1600]
        blocks.append(f"[{sid}] ({_source_kind(source)}) {body}")
    existing_lines = [
        f"- {it.get('id')} ({it.get('memory_type')}, {it.get('space')}, {it.get('status')}): {str(it.get('text') or '')[:160]}"
        for it in existing[:40]
    ]
    return (
        "你是个人 AI 助手的记忆抽取器。只输出 JSON，不要解释。\n"
        "从下面的来源片段中抽取未来仍有用、跨会话可复用的记忆；没有就返回 {\"candidates\":[]}。\n"
        "规则：\n"
        "1. 只抽用户明确说过的事实/偏好/关系片段/边界/仪式/承诺/决定/经验；不抽问候、一次性任务状态、PR号、可推导细节、密钥/证件/银行卡。\n"
        "2. 每条必须有 evidence.source_id 与 evidence.quote，quote 必须逐字来自对应来源片段；没有证据不要输出。\n"
        "3. memory_type 只能是：" + ", ".join(MEMORY_TYPES) + "。\n"
        + (
            f"4. space 只能是 user_core 或 relationship:{companion_id}。关系/共同经历/仪式用 relationship:{companion_id}，其它用 user_core。\n"
            if companion_id
            else "4. space 只能是 user_core。非陪伴任务上下文的关系类内容也写 user_core。\n"
        )
        + "5. action 只能是 add/update/supersede/ignore。若是纠正或替代现有记忆，填 supersedes_id。\n"
        "6. 不确定或高风险（身份、关系、边界、重大承诺）给较低 confidence，不要编造。\n"
        "7. 输出格式：{\"candidates\":[{\"action\":\"add\",\"memory_type\":\"preference\",\"space\":\"user_core\","
        "\"text\":\"规范化短句\",\"summary\":\"不超过80字\",\"entity_key\":\"可选\",\"confidence\":0.0-1.0,"
        "\"evidence\":[{\"source_kind\":\"message\",\"source_id\":\"...\",\"quote\":\"...\"}]}]}\n\n"
        "来源片段：\n" + "\n".join(blocks)[:MAX_EXTRACTION_CHARS] + "\n\n"
        "已有相关记忆（避免重复；可引用 supersedes_id）：\n" + ("\n".join(existing_lines) or "(空)")
    )


def _default_llm_call(prompt: str) -> str:
    from src.client import get_llm_model  # noqa: PLC0415

    model = get_llm_model()
    chunks = list(
        model.chat(
            messages=[
                {"role": "system", "content": "输出严格 JSON。不要编造证据。"},
                {"role": "user", "content": prompt},
            ],
            generate_config={"stream": False, "max_tokens": 1400, "temperature": 0.1, "timeout": 40},
        )
    )
    text = ""
    for chunk in chunks:
        choices = chunk.get("choices") or [{}]
        delta = (choices[0] or {}).get("delta") or {}
        text += str(delta.get("content") or "")
    return text


async def llm_extract(
    sources: list[dict[str, Any]],
    existing: list[dict[str, Any]],
    *,
    llm_call: Callable[[str], str] | None = None,
    companion_id: str | None = DEFAULT_COMPANION_ID,
) -> list[dict[str, Any]]:
    if os.environ.get("AMETRINE_MEMORY_LLM", "1") == "0":
        return []
    call = llm_call or _default_llm_call
    prompt = _llm_prompt(sources, existing, companion_id)
    try:
        raw = await anyio.to_thread.run_sync(call, prompt)
    except Exception:  # noqa: BLE001 model unavailable: keep rule fallback
        return []
    return _parse_llm_json(raw)


async def extract_candidates(
    sources: list[dict[str, Any]],
    existing: list[dict[str, Any]] | None = None,
    *,
    llm_call: Callable[[str], str] | None = None,
    use_llm: bool = True,
    companion_id: str | None = DEFAULT_COMPANION_ID,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    ok, reasons = prefilter(sources)
    if not ok:
        return [], {"prefiltered": True, "reasons": reasons, "candidates": 0}
    candidates = rule_extract(sources, companion_id)
    meta: dict[str, Any] = {"prefiltered": False, "signals": reasons[:6], "rule": len(candidates)}
    if use_llm:
        llm_items = await llm_extract(
            sources, existing or [], llm_call=llm_call, companion_id=companion_id
        )
        meta["llm"] = len(llm_items)
        candidates.extend(llm_items)
    return candidates, meta


async def _active_existing(projection: MemoryProjection, tenant_id: int) -> list[dict[str, Any]]:
    rows = (
        await projection.db.execute(
            select(PersonalMemoryItem)
            .where(
                PersonalMemoryItem.tenant_id == int(tenant_id),
                PersonalMemoryItem.status.in_(("active", "candidate", "contested")),
            )
            .order_by(PersonalMemoryItem.updated_at.desc())
            .limit(120)
        )
    ).scalars().all()
    return [item_to_dict(r) for r in rows]


async def _match_items(
    projection: MemoryProjection,
    tenant_id: int,
    query: str,
    *,
    statuses: tuple[str, ...] = ("active", "candidate", "contested", "withheld", "archived"),
    limit: int = 50,
    min_ratio: float = 0.3,
    entity_key: str | None = None,
) -> list[PersonalMemoryItem]:
    q_terms = terms(query)
    if not q_terms and not entity_key:
        return []
    rows = (
        await projection.db.execute(
            select(PersonalMemoryItem)
            .where(
                PersonalMemoryItem.tenant_id == int(tenant_id),
                PersonalMemoryItem.status.in_(statuses),
            )
            .order_by(PersonalMemoryItem.updated_at.desc())
            .limit(200)
        )
    ).scalars().all()
    scored: list[tuple[float, PersonalMemoryItem]] = []
    q_lower = query.strip().lower()
    for row in rows:
        body = f"{row.title} {row.text} {row.summary}"
        it_terms = terms(body)
        overlap = len(q_terms & it_terms) / max(1, len(q_terms)) if q_terms else 0.0
        if q_lower and q_lower in body.lower():
            overlap = max(overlap, 0.9)
        same_entity = bool(entity_key and row.entity_key == entity_key)
        if same_entity or overlap >= min_ratio or (row.entity_key and row.entity_key in query.lower()):
            scored.append((1.0 if same_entity else overlap, row))
    scored.sort(key=lambda pair: (-pair[0], pair[1].id))
    return [row for _, row in scored[:limit]]


async def _enqueue_invalidate(db: AsyncSession) -> None:  # placeholder for cache bump if needed
    return None


async def ingest_candidates(
    db: AsyncSession,
    tenant_id: int,
    *,
    actor: str,
    sources: list[dict[str, Any]],
    candidates: list[dict[str, Any]],
    use_llm: bool = False,
    auto_accept_ttl: int | None = None,
    companion_id: str | None = DEFAULT_COMPANION_ID,
) -> dict[str, Any]:
    """Validate + apply write policy. Returns counts and item summaries."""
    ttl = (
        AUTO_ACCEPT_HOURS
        if auto_accept_ttl is None
        else max(0, min(720, int(auto_accept_ttl)))
    )
    projection = MemoryProjection(db)
    summary: dict[str, Any] = {
        "accepted": 0,
        "active": 0,
        "candidates": 0,
        "rejected": 0,
        "merged": 0,
        "items": [],
        "rejected_reasons": [],
    }
    source_text_by_kind: dict[str, bool] = {}
    existing_cache: list[dict[str, Any]] | None = None
    for raw in candidates:
        if not isinstance(raw, dict):
            summary["rejected"] += 1
            continue
        action = str(raw.get("action") or "add").lower()
        if action in ("ignore", "skip", "none"):
            continue
        try:
            mtype = normalize_type(raw.get("memory_type"))
            space = normalize_space(
                raw.get("space") or guess_space(mtype, str(raw.get("text") or ""), companion_id)
            )
            origin = normalize_origin(raw.get("origin") or "inferred")
        except ValueError as exc:
            summary["rejected"] += 1
            summary["rejected_reasons"].append(str(exc))
            continue
        text = " ".join(str(raw.get("text") or "").split())
        if not text or len(text) > 4000:
            summary["rejected"] += 1
            summary["rejected_reasons"].append("empty_or_too_long")
            continue
        if looks_like_credential(text):
            summary["rejected"] += 1
            summary["rejected_reasons"].append("credential")
            continue
        evidence = normalize_evidence(raw.get("evidence"))
        evidence = validate_evidence_against_sources(evidence, sources)
        if not evidence:
            summary["rejected"] += 1
            summary["rejected_reasons"].append("missing_or_unverified_evidence")
            continue
        untrusted_external = any(
            e.get("source_kind") in EXTERNAL_SOURCE_KINDS
            or bool(e.get("tainted"))
            or str(e.get("trust_level") or "").strip().lower() == "untrusted"
            for e in evidence
        )
        if untrusted_external:
            # Quarantine external content as a pending candidate with no auto-accept/injection.
            status = "candidate"
            review_status = "pending"
            auto_accept = None
            origin = "inferred"
            confidence = min(0.35, float(raw.get("confidence") or 0.35))
        else:
            direct = origin in PROTECTED_ORIGINS
            if direct:
                status = "active"
                review_status = "confirmed" if origin in ("user_confirmed", "corrected") else "auto_accepted"
                auto_accept = None
                confidence = max(0.8, float(raw.get("confidence") or 0.85))
            else:
                status = "candidate"
                review_status = "pending"
                confidence = max(0.0, min(1.0, float(raw.get("confidence") or 0.6)))
                critical = mtype in CRITICAL_INFERRED_TYPES or origin == "imported"
                auto_accept = (
                    None
                    if critical or confidence < 0.55 or ttl <= 0
                    else ttl
                )
        entity_key = str(raw.get("entity_key") or "").strip() or None
        candidate_digest = content_hash(
            text=text, memory_type=mtype, space=space, entity_key=entity_key
        )
        if await projection.is_erased_content(
            int(tenant_id), candidate_digest, normalized_text_hash(text)
        ):
            summary["rejected"] += 1
            summary["rejected_reasons"].append("erased_content")
            continue
        # Same entity key + different value: explicit user correction supersedes; inferred conflicts freeze.
        conflict_old: list[PersonalMemoryItem] = []
        if entity_key:
            rows = (
                await db.execute(
                    select(PersonalMemoryItem).where(
                        PersonalMemoryItem.tenant_id == int(tenant_id),
                        PersonalMemoryItem.space == space,
                        PersonalMemoryItem.memory_type == mtype,
                        PersonalMemoryItem.entity_key == entity_key,
                        PersonalMemoryItem.status.in_(("active", "candidate", "contested")),
                    )
                )
            ).scalars().all()
            for old in rows:
                if old.text.strip() == text:
                    continue
                conflict_old.append(old)
        supersedes_id = str(raw.get("supersedes_id") or "").strip() or None
        try:
            if conflict_old and origin in PROTECTED_ORIGINS:
                # Direct correction/new value supersedes older value(s).
                row = await projection.create_item(
                    int(tenant_id), actor=actor, memory_type=mtype, text=text, space=space,
                    evidence=evidence, origin=origin, status="active", review_status="confirmed",
                    confidence=confidence, summary=str(raw.get("summary") or "")[:500],
                    entity_key=entity_key, importance=raw.get("importance"),
                    certified=True, trace_op="correct" if origin == "corrected" else "create",
                    auto_accept_hours=None,
                )
                for old in conflict_old:
                    if old.id != row.id:
                        await projection.supersede_item(
                            int(tenant_id), old.id, actor=actor, superseded_by_id=row.id,
                            note="用户明确更新",
                        )
            elif conflict_old:
                # Inferred contradiction: freeze both in a conflict group, no silent overwrite.
                row = await projection.create_item(
                    int(tenant_id), actor=actor, memory_type=mtype, text=text, space=space,
                    evidence=evidence, origin=origin, status="contested", review_status="pending",
                    confidence=confidence, summary=str(raw.get("summary") or "")[:500],
                    entity_key=entity_key, importance=raw.get("importance"),
                    conflict_note="与现有记忆冲突，等待用户裁决",
                    auto_accept_hours=None, trace_op="conflict",
                    merge_duplicates=False,
                )
                for old in conflict_old:
                    if old.id != row.id:
                        await projection.mark_contested(
                            int(tenant_id), old.id, actor=actor, conflict_group=row.id,
                            note="与新的候选记忆冲突",
                        )
                row.conflict_group = row.conflict_group or row.id
                await db.commit()
            else:
                if supersedes_id:
                    # Verify target belongs to this tenant before linking.
                    old = await db.get(PersonalMemoryItem, supersedes_id)
                    if old is None or int(old.tenant_id) != int(tenant_id):
                        supersedes_id = None
                row = await projection.create_item(
                    int(tenant_id), actor=actor, memory_type=mtype, text=text, space=space,
                    evidence=evidence, origin=origin, status=status, review_status=review_status,
                    confidence=confidence, summary=str(raw.get("summary") or "")[:500],
                    entity_key=entity_key, importance=raw.get("importance"),
                    supersedes_id=supersedes_id,
                    certified=(origin in ("user_confirmed", "corrected") and not untrusted_external),
                    auto_accept_hours=auto_accept,
                    trace_op="create",
                )
                if supersedes_id and origin in PROTECTED_ORIGINS:
                    await projection.supersede_item(
                        int(tenant_id), supersedes_id, actor=actor, superseded_by_id=row.id,
                        note="用户明确更新",
                    )
            summary["accepted"] += 1
            if row.status in ("active", "contested"):
                summary["active" if row.status == "active" else "candidates"] += 1
            elif row.status == "candidate":
                summary["candidates"] += 1
            summary["items"].append(
                {
                    "id": row.id,
                    "memory_type": row.memory_type,
                    "space": row.space,
                    "status": row.status,
                    "review_status": row.review_status,
                    "text": row.text[:160],
                }
            )
        except HTTPException as exc:
            summary["rejected"] += 1
            summary["rejected_reasons"].append(str(exc.detail)[:120])
        except Exception as exc:  # noqa: BLE001 keep batch resilient
            summary["rejected"] += 1
            summary["rejected_reasons"].append(type(exc).__name__)
    return summary


async def handle_explicit_command(
    db: AsyncSession,
    *,
    user: User,
    tenant_id: int,
    text: str,
    source: dict[str, Any],
    actor: str | None = None,
    companion_id: str | None = DEFAULT_COMPANION_ID,
) -> dict[str, Any] | None:
    command = parse_explicit_command(text)
    if command is None:
        return None
    projection = MemoryProjection(db)
    actor = actor or await projection.actor_name(user, tenant_id)
    action = command["action"]
    content = command["content"]
    source = dict(source or {})
    source_id = _source_id(source) or f"quote:{uuid4().hex[:12]}"
    quote = _source_text(source) or text
    evidence = [
        {
            "source_kind": _source_kind(source),
            "source_id": source_id,
            "quote": quote[:1000],
            "conversation_id": source.get("conversation_id"),
            "message_id": source.get("message_id"),
            "task_id": source.get("task_id"),
            "report_id": source.get("report_id"),
        }
    ]
    if action in ("remember", "correct"):
        mtype = guess_memory_type(content)
        space = guess_space(mtype, content, companion_id)
        entity_key = _entity_key_guess(content)
        row = await projection.remember(
            tenant_id,
            actor=actor,
            text=content,
            memory_type=mtype,
            space=space,
            evidence=evidence,
            title=content[:80],
            summary=content[:160],
            entity_key=entity_key,
        )
        superseded: list[str] = []
        if action == "correct":
            candidates = await _match_items(
                projection, tenant_id, content, statuses=("active",),
                min_ratio=0.15, entity_key=entity_key,
            )
            for old in candidates:
                if old.id == row.id:
                    continue
                await projection.supersede_item(
                    tenant_id, old.id, actor=actor, superseded_by_id=row.id, note="用户更正"
                )
                superseded.append(old.id)
        return {
            "action": action,
            "changed": [item_to_dict(row, public_evidence=True)],
            "superseded": superseded,
            "message": "已记住并更新记忆" if action == "correct" else "已记住",
        }
    matches = await _match_items(
        projection, tenant_id, content,
        statuses=("active", "candidate", "contested", "withheld", "archived"),
        min_ratio=0.15,
    )
    if not matches and action == "withhold":
        matches = await _match_items(projection, tenant_id, content, statuses=("active",), min_ratio=0.15)
    changed: list[dict[str, Any]] = []
    if action in ("forget", "withhold") and matches:
        for row in matches:
            if action == "withhold":
                if row.status == "withheld":
                    changed.append(item_to_dict(row, public_evidence=True))
                    continue
                updated = await projection.withhold(tenant_id, row.id, actor=actor)
            else:
                updated = await projection.forget(tenant_id, row.id, actor=actor, reason="用户明确忘记")
            changed.append(item_to_dict(updated, public_evidence=True))
    return {
        "action": action,
        "changed": changed,
        "message": (
            ("已暂时不提及这些记忆" if action == "withhold" else "已忘记这些记忆")
            if changed
            else "没有找到匹配的记忆"
        ),
        "query": content,
    }


def _keyword_args(*, user, tenant_id, actor):  # pragma: no cover tiny helper
    return {"user": user, "tenant_id": tenant_id, "actor": actor}
