"""Database projection and lifecycle operations for the Personal Memory Core.

`personal_ledger` is the append-only source of truth. Every state mutation also
appends a `kind="memory"` trace row carrying the resulting item snapshot, so
`rebuild()` can reconstruct the projection without touching raw evidence.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.models import (
    PersonalLedger,
    PersonalMemoryFeedback,
    PersonalMemoryItem,
    TenantMember,
    User,
)

from . import decisions as decision_mod
from .typed import (
    DEFAULT_SPACE,
    MEMORY_TYPES,
    SIGNALS,
    auto_accept_deadline,
    clamp,
    classify_trust,
    content_hash,
    decay_class_for,
    ensure_aware,
    item_id_for,
    looks_like_credential,
    normalize_evidence,
    normalize_origin,
    normalize_review_status,
    normalize_space,
    normalize_status,
    normalize_type,
    normalized_text_hash,
    now_utc,
    serialize_evidence_public,
    terms,
    TYPE_IMPORTANCE,
)


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    value = ensure_aware(value)
    return value.isoformat() if value else None


def _dt(value: Any) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return ensure_aware(value)
    try:
        return ensure_aware(datetime.fromisoformat(str(value)))
    except ValueError:
        return None


def item_to_dict(row: PersonalMemoryItem, *, public_evidence: bool = False) -> dict[str, Any]:
    evidence = (
        serialize_evidence_public(row.evidence)
        if public_evidence
        else list(row.evidence or [])
    )
    return {
        "id": row.id,
        "space": row.space,
        "memory_type": row.memory_type,
        "status": row.status,
        "review_status": row.review_status,
        "origin": row.origin,
        "trust_level": row.trust_level or "caution",
        "tainted": bool(row.tainted),
        "title": row.title,
        "text": row.text,
        "summary": row.summary,
        "entity_key": row.entity_key,
        "evidence": evidence,
        "valid_from": _iso(row.valid_from),
        "valid_until": _iso(row.valid_until),
        "observed_at": _iso(row.observed_at),
        "recorded_at": _iso(row.recorded_at),
        "confidence": row.confidence,
        "importance": row.importance,
        "decay_class": row.decay_class,
        "use_count": row.use_count,
        "cited_count": row.cited_count,
        "last_used_at": _iso(row.last_used_at),
        "pinned": bool(row.pinned),
        "certified": bool(row.certified),
        "certified_at": _iso(row.certified_at),
        "supersedes_id": row.supersedes_id,
        "superseded_by_id": row.superseded_by_id,
        "conflict_group": row.conflict_group,
        "conflict_note": row.conflict_note,
        "due_at": _iso(row.due_at),
        "review_due_at": _iso(row.review_due_at),
        "auto_accept_at": _iso(row.auto_accept_at),
        "content_hash": row.content_hash,
        "version": row.version,
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
    }


def _snapshot(row: PersonalMemoryItem | dict[str, Any]) -> dict[str, Any]:
    if isinstance(row, PersonalMemoryItem):
        data = item_to_dict(row)
    else:
        data = dict(row)
    # Keep dates JSON-serialisable for ledger provenance.
    for key in (
        "valid_from", "valid_until", "observed_at", "recorded_at", "last_used_at",
        "certified_at", "due_at", "review_due_at", "auto_accept_at", "created_at", "updated_at",
    ):
        value = data.get(key)
        if isinstance(value, datetime):
            data[key] = _iso(value)
    return data


class MemoryProjection:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def actor_name(self, user: User | None, tenant_id: int | None = None) -> str:
        if user is not None:
            personal = (user.preferences or {}).get("personal") or {}
            if personal.get("actor"):
                return str(personal["actor"])
        return "memory"

    async def _append_trace(
        self,
        tenant_id: int,
        *,
        actor: str,
        op: str,
        item: PersonalMemoryItem,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        from .service import PersonalService  # noqa: PLC0415

        snapshot = _snapshot(item)
        provenance = {
            "memory_op": op,
            "memory_id": item.id,
            "snapshot": snapshot,
            **(extra or {}),
        }
        trace = await PersonalService(self.db)._append(
            tenant_id,
            text=f"[memory:{op}] {item.id} v{item.version}",
            actor=actor,
            kind="memory",
            source="memory_core",
            provenance=provenance,
            commit=False,
        )
        return trace

    async def _get_owned(
        self, tenant_id: int, item_id: str, *, allow_tombstone: bool = True
    ) -> PersonalMemoryItem:
        row = await self.db.get(PersonalMemoryItem, str(item_id))
        if row is None or int(row.tenant_id) != int(tenant_id):
            raise HTTPException(status_code=404, detail="记忆不存在")
        if not allow_tombstone and row.status == "retracted":
            raise HTTPException(status_code=404, detail="记忆不存在")
        return row

    async def is_erased_content(
        self,
        tenant_id: int,
        content_hash_value: str,
        text_hash_value: str | None = None,
    ) -> bool:
        if not content_hash_value:
            return False
        hash_match = or_(
            PersonalLedger.provenance["content_hash"].astext == str(content_hash_value),
            PersonalLedger.provenance["content_hashes"].astext.ilike(
                f"%{content_hash_value}%"
            ),
        )
        if text_hash_value:
            hash_match = or_(
                hash_match,
                PersonalLedger.provenance["text_hashes"].astext.ilike(
                    f"%{text_hash_value}%"
                ),
            )
        row = await self.db.scalar(
            select(PersonalLedger.id)
            .where(
                PersonalLedger.tenant_id == int(tenant_id),
                PersonalLedger.kind == "memory",
                PersonalLedger.provenance["memory_op"].astext == "erase",
                hash_match,
            )
            .limit(1)
        )
        return row is not None



    async def create_item(
        self,
        tenant_id: int,
        *,
        actor: str = "memory",
        memory_type: str,
        text: str,
        space: str = DEFAULT_SPACE,
        title: str = "",
        summary: str = "",
        entity_key: str | None = None,
        evidence: list[dict[str, Any]] | None = None,
        origin: str = "inferred",
        status: str = "candidate",
        review_status: str = "pending",
        confidence: float = 0.5,
        importance: float | None = None,
        pinned: bool = False,
        certified: bool = False,
        supersedes_id: str | None = None,
        conflict_group: str | None = None,
        conflict_note: str | None = None,
        due_at: datetime | None = None,
        auto_accept_hours: int | None = 72,
        observed_at: datetime | None = None,
        valid_from: datetime | None = None,
        valid_until: datetime | None = None,
        trace_op: str = "create",
        trace_extra: dict[str, Any] | None = None,
        merge_duplicates: bool = True,
        allow_recreate: bool = False,
    ) -> PersonalMemoryItem:
        try:
            mtype = normalize_type(memory_type)
            space_name = normalize_space(space)
            origin_name = normalize_origin(origin)
            status_name = normalize_status(status)
            review_name = normalize_review_status(review_status)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        clean_text = " ".join((text or "").split())
        if not clean_text:
            raise HTTPException(status_code=422, detail="记忆正文不能为空")
        if len(clean_text) > 4000:
            raise HTTPException(status_code=422, detail="记忆正文过长")
        if looks_like_credential(clean_text):
            raise HTTPException(status_code=422, detail="检测到凭据/密钥内容，拒绝写入记忆")
        evidence_list = normalize_evidence(evidence)
        if not evidence_list:
            raise HTTPException(status_code=422, detail="记忆必须带可核对的证据来源")
        trust_level, tainted = classify_trust(origin_name, evidence_list)
        digest = content_hash(text=clean_text, memory_type=mtype, space=space_name, entity_key=entity_key)
        item_id = item_id_for(tenant_id=int(tenant_id), content_hash_value=digest)
        erased = await self.is_erased_content(
            int(tenant_id), digest, normalized_text_hash(clean_text)
        )
        if erased:
            if not allow_recreate:
                raise HTTPException(status_code=409, detail="该内容已被彻底擦除")
            # Explicit user remember may recreate the content as a fresh card after erasure.
            item_id = item_id_for(
                tenant_id=int(tenant_id), content_hash_value=digest, salt=uuid4().hex[:8]
            )
        existing = await self.db.get(PersonalMemoryItem, item_id)
        now = now_utc()
        if existing is not None:
            if existing.status == "retracted":
                # An explicit new statement can recreate a forgotten memory as a new card.
                item_id = item_id_for(
                    tenant_id=int(tenant_id), content_hash_value=digest, salt=uuid4().hex[:8]
                )
            else:
                if merge_duplicates:
                    merged = list(existing.evidence or [])
                    known = {(e.get("source_id"), e.get("quote")) for e in merged}
                    for entry in evidence_list:
                        key = (entry.get("source_id"), entry.get("quote"))
                        if key not in known:
                            merged.append(entry)
                            known.add(key)
                    existing.evidence = merged[:12]
                    merged_trust, merged_tainted = classify_trust(
                        existing.origin, existing.evidence
                    )
                    existing.trust_level = merged_trust
                    existing.tainted = merged_tainted
                    if status_name == "active" and existing.status == "candidate" and review_name == "confirmed":
                        existing.status = "active"
                        existing.review_status = "confirmed"
                    if pinned:
                        existing.pinned = True
                    if certified:
                        existing.certified = True
                        existing.certified_at = existing.certified_at or now
                    existing.version = int(existing.version or 1) + 1
                    existing.updated_at = now
                    await self._append_trace(
                        tenant_id, actor=actor, op="merge", item=existing, extra=trace_extra
                    )
                    await self.db.commit()
                    await self.db.refresh(existing)
                    return existing
                item_id = item_id_for(
                    tenant_id=int(tenant_id), content_hash_value=digest, salt=uuid4().hex[:8]
                )
                existing = None
        now = now_utc()
        row = PersonalMemoryItem(
            id=item_id,
            tenant_id=int(tenant_id),
            space=space_name,
            memory_type=mtype,
            status=status_name,
            review_status=review_name,
            origin=origin_name,
            trust_level=trust_level,
            tainted=tainted,
            title=(title or "")[:200],
            text=clean_text,
            summary=(summary or "")[:500],
            entity_key=(entity_key or None),
            evidence=evidence_list,
            valid_from=ensure_aware(valid_from) or ensure_aware(observed_at) or now,
            valid_until=ensure_aware(valid_until),
            observed_at=ensure_aware(observed_at) or now,
            recorded_at=now,
            confidence=clamp(confidence, 0.5),
            importance=clamp(importance if importance is not None else TYPE_IMPORTANCE.get(mtype, 0.55)),
            decay_class=decay_class_for(mtype),
            pinned=bool(pinned),
            certified=bool(certified),
            certified_at=now if certified else None,
            supersedes_id=supersedes_id,
            conflict_group=conflict_group,
            conflict_note=conflict_note,
            due_at=ensure_aware(due_at),
            auto_accept_at=(
                auto_accept_deadline(now, auto_accept_hours)
                if status_name == "candidate" and review_name == "pending" and auto_accept_hours is not None
                else None
            ),
            content_hash=digest,
            version=1,
        )
        self.db.add(row)
        await self.db.flush()
        await self._append_trace(
            tenant_id, actor=actor, op=trace_op, item=row, extra=trace_extra
        )
        await self.db.commit()
        await self.db.refresh(row)
        return row

    async def remember(
        self,
        tenant_id: int,
        *,
        actor: str,
        text: str,
        memory_type: str = "preference",
        space: str = DEFAULT_SPACE,
        evidence: list[dict[str, Any]] | None = None,
        importance: float | None = None,
        pinned: bool = False,
        title: str = "",
        summary: str = "",
        entity_key: str | None = None,
    ) -> PersonalMemoryItem:
        """Explicit user remember: immediate active + certified + user-confirmed."""
        return await self.create_item(
            tenant_id,
            actor=actor,
            memory_type=memory_type,
            text=text,
            space=space,
            title=title,
            summary=summary,
            entity_key=entity_key,
            evidence=evidence,
            origin="user_stated",
            status="active",
            review_status="confirmed",
            confidence=0.95,
            importance=importance if importance is not None else 0.8,
            pinned=pinned,
            certified=True,
            auto_accept_hours=None,
            trace_op="remember",
            allow_recreate=True,
        )

    async def update_item(
        self,
        tenant_id: int,
        item_id: str,
        *,
        actor: str,
        text: str | None = None,
        title: str | None = None,
        summary: str | None = None,
        memory_type: str | None = None,
        space: str | None = None,
        importance: float | None = None,
        pinned: bool | None = None,
        certified: bool | None = None,
        status: str | None = None,
        conflict_note: str | None = None,
        op: str = "update",
    ) -> PersonalMemoryItem:
        row = await self._get_owned(tenant_id, item_id)
        if row.status == "retracted":
            raise HTTPException(status_code=409, detail="已忘记的记忆不能编辑，请重新记住")
        changed = False
        if text is not None:
            clean = " ".join(text.split())
            if not clean:
                raise HTTPException(status_code=422, detail="记忆正文不能为空")
            if len(clean) > 4000:
                raise HTTPException(status_code=422, detail="记忆正文过长")
            if looks_like_credential(clean):
                raise HTTPException(status_code=422, detail="检测到凭据/密钥内容，拒绝写入记忆")
            if clean != row.text:
                row.text = clean
                changed = True
        if title is not None:
            row.title = title[:200]
            changed = True
        if summary is not None:
            row.summary = summary[:500]
            changed = True
        if memory_type is not None:
            try:
                row.memory_type = normalize_type(memory_type)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            row.decay_class = decay_class_for(row.memory_type)
            changed = True
        if space is not None:
            try:
                row.space = normalize_space(space)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            changed = True
        if importance is not None:
            row.importance = clamp(importance)
            changed = True
        if pinned is not None:
            row.pinned = bool(pinned)
            changed = True
        if certified is not None:
            row.certified = bool(certified)
            row.certified_at = now_utc() if row.certified else None
            changed = True
        if status is not None:
            try:
                row.status = normalize_status(status)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            changed = True
        if conflict_note is not None:
            row.conflict_note = conflict_note
            changed = True
        if text is not None or memory_type is not None or space is not None:
            row.content_hash = content_hash(
                text=row.text, memory_type=row.memory_type, space=row.space, entity_key=row.entity_key
            )
        # User edits are protected from automatic rewriting.
        row.certified = True if row.certified else bool(certified)
        row.certified_at = row.certified_at or now_utc()
        if op in ("edit", "update"):
            if row.origin in ("inferred", "imported"):
                row.origin = "user_confirmed"
                row.review_status = "confirmed"
                if row.status == "candidate":
                    row.status = "active"
            if row.tainted or row.trust_level == "untrusted":
                row.trust_level = "trusted"
                row.tainted = False
        if changed:
            row.version = int(row.version or 1) + 1
            row.updated_at = now_utc()
            await self._append_trace(tenant_id, actor=actor, op=op, item=row)
            await self.db.commit()
            await self.db.refresh(row)
        return row

    async def _state_change(
        self,
        tenant_id: int,
        item_id: str,
        *,
        actor: str,
        op: str,
        new_values: dict[str, Any],
        extra: dict[str, Any] | None = None,
    ) -> PersonalMemoryItem:
        row = await self._get_owned(tenant_id, item_id)
        for key, value in new_values.items():
            setattr(row, key, value)
        row.version = int(row.version or 1) + 1
        row.updated_at = now_utc()
        await self._append_trace(tenant_id, actor=actor, op=op, item=row, extra=extra)
        await self.db.commit()
        await self.db.refresh(row)
        return row

    async def accept_candidate(
        self, tenant_id: int, item_id: str, *, actor: str, text: str | None = None
    ) -> PersonalMemoryItem:
        row = await self._get_owned(tenant_id, item_id)
        if row.status not in ("candidate", "contested"):
            raise HTTPException(status_code=409, detail=f"当前状态 {row.status} 不能收录为候选")
        values: dict[str, Any] = {
            "status": "active",
            "review_status": "confirmed",
            "origin": "user_confirmed",
            "trust_level": "trusted",
            "tainted": False,
            "certified": True,
            "certified_at": now_utc(),
            "auto_accept_at": None,
        }
        if text is not None:
            values["text"] = " ".join(text.split())
            if not values["text"]:
                raise HTTPException(status_code=422, detail="记忆正文不能为空")
            if looks_like_credential(values["text"]):
                raise HTTPException(status_code=422, detail="检测到凭据/密钥内容，拒绝写入记忆")
            values["content_hash"] = content_hash(
                text=values["text"], memory_type=row.memory_type, space=row.space, entity_key=row.entity_key
            )
        return await self._state_change(
            tenant_id, item_id, actor=actor, op="accept_candidate", new_values=values
        )

    async def reject_candidate(
        self, tenant_id: int, item_id: str, *, actor: str
    ) -> PersonalMemoryItem:
        row = await self._get_owned(tenant_id, item_id)
        if row.status not in ("candidate", "contested"):
            raise HTTPException(status_code=409, detail=f"当前状态 {row.status} 不能拒绝")
        return await self._state_change(
            tenant_id, item_id, actor=actor, op="reject_candidate",
            new_values={"status": "rejected", "review_status": "rejected", "auto_accept_at": None},
        )

    async def withhold(self, tenant_id: int, item_id: str, *, actor: str) -> PersonalMemoryItem:
        row = await self._get_owned(tenant_id, item_id)
        if row.status == "retracted":
            raise HTTPException(status_code=409, detail="已忘记的记忆不能暂不使用")
        return await self._state_change(
            tenant_id, item_id, actor=actor, op="withhold",
            new_values={"status": "withheld", "auto_accept_at": None},
        )

    async def restore_withheld(self, tenant_id: int, item_id: str, *, actor: str) -> PersonalMemoryItem:
        row = await self._get_owned(tenant_id, item_id)
        if row.status != "withheld":
            raise HTTPException(status_code=409, detail=f"当前状态 {row.status} 不是暂不使用")
        return await self._state_change(
            tenant_id, item_id, actor=actor, op="restore",
            new_values={"status": "active"},
        )

    async def forget(
        self, tenant_id: int, item_id: str, *, actor: str, reason: str = ""
    ) -> PersonalMemoryItem:
        row = await self._get_owned(tenant_id, item_id)
        if row.status == "retracted":
            return row
        redacted = "[已忘记]"
        return await self._state_change(
            tenant_id, item_id, actor=actor, op="forget",
            new_values={
                "status": "retracted",
                "review_status": "rejected",
                "text": redacted,
                "title": "",
                "summary": "",
                "evidence": [{"source_kind": "tombstone", "source_id": item_id, "quote": "[redacted]", "quote_hash": ""}],
                "content_hash": content_hash(text=redacted, memory_type=row.memory_type, space=row.space, entity_key=row.entity_key),
                "pinned": False,
                "certified": True,
                "certified_at": row.certified_at or now_utc(),
                "auto_accept_at": None,
                "conflict_note": (reason or "")[:500] or None,
            },
            extra={"reason": (reason or "")[:200]},
        )

    async def add_evidence(
        self, tenant_id: int, item_id: str, *, actor: str, evidence: list[dict[str, Any]]
    ) -> PersonalMemoryItem:
        row = await self._get_owned(tenant_id, item_id)
        incoming = normalize_evidence(evidence)
        merged = list(row.evidence or [])
        known = {(e.get("source_id"), e.get("quote")) for e in merged}
        for entry in incoming:
            key = (entry.get("source_id"), entry.get("quote"))
            if key not in known:
                merged.append(entry)
                known.add(key)
        return await self._state_change(
            tenant_id, item_id, actor=actor, op="merge",
            new_values={"evidence": merged[:12]},
        )

    async def feedback(
        self,
        tenant_id: int,
        item_id: str,
        *,
        user_id: int,
        actor: str,
        signal: str,
        note: str = "",
        source_kind: str = "",
        source_id: str = "",
    ) -> PersonalMemoryItem:
        if signal not in SIGNALS:
            raise HTTPException(status_code=422, detail="不支持的记忆反馈")
        row = await self._get_owned(tenant_id, item_id)
        self.db.add(
            PersonalMemoryFeedback(
                tenant_id=int(tenant_id),
                user_id=int(user_id),
                item_id=row.id,
                signal=signal,
                source_kind=(source_kind or "")[:24],
                source_id=(source_id or "")[:160],
                note=(note or "")[:500],
            )
        )
        now = now_utc()
        row.updated_at = now
        row.version = int(row.version or 1) + 1
        if signal == "helpful":
            row.confidence = clamp(float(row.confidence or 0.5) + 0.05)
            row.use_count = int(row.use_count or 0) + 1
            row.cited_count = int(row.cited_count or 0) + 1
            row.last_used_at = now
        elif signal in ("stale", "wrong"):
            row.confidence = clamp(float(row.confidence or 0.5) - 0.15)
            if row.status == "active":
                row.status = "contested"
                row.conflict_note = f"用户反馈：{signal}" + (f"（{note[:120]}）" if note else "")
        elif signal == "corrected":
            row.confidence = clamp(float(row.confidence or 0.5) - 0.1)
            if row.status == "active":
                row.status = "contested"
                row.conflict_note = "用户已纠正，等待更新" + (f"：{note[:120]}" if note else "")
        await self._append_trace(
            tenant_id, actor=actor, op="feedback",
            item=row, extra={"signal": signal, "note": (note or "")[:200]},
        )
        await self.db.commit()
        await self.db.refresh(row)
        return row

    async def mark_used(
        self,
        tenant_id: int,
        item_ids: list[str],
        *,
        cited_ids: list[str] | None = None,
    ) -> None:
        if not item_ids:
            return
        cited = set(cited_ids or [])
        now = now_utc()
        rows = (
            await self.db.execute(
                select(PersonalMemoryItem).where(
                    PersonalMemoryItem.tenant_id == int(tenant_id),
                    PersonalMemoryItem.id.in_(list(item_ids)),
                )
            )
        ).scalars().all()
        for row in rows:
            row.use_count = int(row.use_count or 0) + 1
            row.last_used_at = now
            if row.id in cited:
                row.cited_count = int(row.cited_count or 0) + 1
        await self.db.commit()

    async def auto_accept_due_candidates(
        self,
        tenant_id: int | None = None,
        *,
        actor: str = "memory",
        track: list[dict[str, Any]] | None = None,
    ) -> int:
        now = now_utc()
        stmt = select(PersonalMemoryItem).where(
            PersonalMemoryItem.status == "candidate",
            PersonalMemoryItem.review_status == "pending",
            PersonalMemoryItem.auto_accept_at.is_not(None),
            PersonalMemoryItem.auto_accept_at <= now,
            PersonalMemoryItem.origin == "inferred",
            PersonalMemoryItem.trust_level != "untrusted",
            PersonalMemoryItem.tainted.is_(False),
        )
        if tenant_id is not None:
            stmt = stmt.where(PersonalMemoryItem.tenant_id == int(tenant_id))
        rows = (await self.db.execute(stmt.limit(200))).scalars().all()
        changed = 0
        for row in rows:
            before = item_to_dict(row)
            row.status = "active"
            row.review_status = "auto_accepted"
            row.version = int(row.version or 1) + 1
            row.updated_at = now
            await self._append_trace(
                row.tenant_id, actor=actor, op="auto_accept_candidate", item=row
            )
            if track is not None:
                track.append(
                    {
                        "op": "auto_accept",
                        "item_id": row.id,
                        "before": before,
                        "after_version": int(row.version or 1),
                    }
                )
            changed += 1
        if changed:
            await self.db.commit()
        return changed

    async def supersede_item(
        self,
        tenant_id: int,
        item_id: str,
        *,
        actor: str,
        superseded_by_id: str,
        note: str = "",
    ) -> PersonalMemoryItem:
        row = await self._get_owned(tenant_id, item_id)
        if row.status == "retracted":
            return row
        now = now_utc()
        return await self._state_change(
            tenant_id,
            item_id,
            actor=actor,
            op="supersede",
            new_values={
                "status": "superseded",
                "superseded_by_id": superseded_by_id,
                "valid_until": row.valid_until or now,
                "conflict_note": (note or "已被更新的记忆替代")[:500],
            },
        )

    async def mark_contested(
        self,
        tenant_id: int,
        item_id: str,
        *,
        actor: str,
        conflict_group: str,
        note: str = "",
    ) -> PersonalMemoryItem:
        row = await self._get_owned(tenant_id, item_id)
        if row.status == "retracted":
            return row
        values: dict[str, Any] = {
            "status": "contested",
            "conflict_group": conflict_group,
            "conflict_note": (note or "存在冲突，等待裁决")[:500],
            "auto_accept_at": None,
        }
        return await self._state_change(
            tenant_id, item_id, actor=actor, op="mark_conflict", new_values=values
        )

    async def restore_archived(self, tenant_id: int, item_id: str, *, actor: str) -> PersonalMemoryItem:
        row = await self._get_owned(tenant_id, item_id)
        if row.status != "archived":
            raise HTTPException(status_code=409, detail=f"当前状态 {row.status} 不是已归档")
        return await self._state_change(
            tenant_id, item_id, actor=actor, op="restore_archive",
            new_values={"status": "active"},
        )

    async def archive_item(self, tenant_id: int, item_id: str, *, actor: str, note: str = "") -> PersonalMemoryItem:
        row = await self._get_owned(tenant_id, item_id)
        if row.status != "active":
            return row
        return await self._state_change(
            tenant_id, item_id, actor=actor, op="archive",
            new_values={"status": "archived", "auto_accept_at": None,
                        "conflict_note": (note or "长期未使用，已归档")[:500]},
        )

    async def list_items(
        self,
        tenant_id: int,
        *,
        status: str | None = None,
        space: str | None = None,
        memory_type: str | None = None,
        q: str = "",
        limit: int = 100,
        offset: int = 0,
    ) -> dict[str, Any]:
        filters = [PersonalMemoryItem.tenant_id == int(tenant_id)]
        if status:
            filters.append(PersonalMemoryItem.status == status)
        if space:
            filters.append(PersonalMemoryItem.space == space)
        if memory_type:
            filters.append(PersonalMemoryItem.memory_type == memory_type)
        if q.strip():
            pattern = f"%{q.strip()}%"
            filters.append(
                func.coalesce(PersonalMemoryItem.text, "").ilike(pattern)
                | func.coalesce(PersonalMemoryItem.title, "").ilike(pattern)
                | func.coalesce(PersonalMemoryItem.summary, "").ilike(pattern)
            )
        total = int(
            await self.db.scalar(
                select(func.count()).select_from(PersonalMemoryItem).where(*filters)
            )
            or 0
        )
        rows = (
            await self.db.execute(
                select(PersonalMemoryItem)
                .where(*filters)
                .order_by(PersonalMemoryItem.updated_at.desc(), PersonalMemoryItem.id.desc())
                .offset(max(0, int(offset)))
                .limit(max(1, min(int(limit), 500)))
            )
        ).scalars().all()
        return {"items": [item_to_dict(r) for r in rows], "total": total}

    async def timeline(
        self,
        tenant_id: int,
        *,
        space: str = "relationship:amy",
        limit: int = 100,
    ) -> dict[str, Any]:
        """Relationship / shared-episode timeline ordered by occurrence date."""
        from sqlalchemy import or_  # noqa: PLC0415

        from .typed import normalize_space  # noqa: PLC0415

        relation_types = ("relationship", "episode", "ritual", "promise", "commitment")
        filters = [
            PersonalMemoryItem.tenant_id == int(tenant_id),
            PersonalMemoryItem.status.notin_(("candidate", "rejected", "retracted")),
        ]
        clean_space = (space or "").strip()
        if clean_space:
            try:
                clean_space = normalize_space(clean_space)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            filters.append(PersonalMemoryItem.space == clean_space)
        else:
            filters.append(PersonalMemoryItem.memory_type.in_(relation_types))
        rows = (
            await self.db.execute(
                select(PersonalMemoryItem)
                .where(*filters)
                .order_by(
                    func.coalesce(
                        PersonalMemoryItem.valid_from,
                        PersonalMemoryItem.observed_at,
                        PersonalMemoryItem.created_at,
                    ).desc(),
                    PersonalMemoryItem.created_at.desc(),
                    PersonalMemoryItem.id.desc(),
                )
                .limit(max(1, min(int(limit), 300)))
            )
        ).scalars().all()
        return {
            "items": [item_to_dict(row, public_evidence=True) for row in rows],
            "total": len(rows),
        }

    async def get_detail(self, tenant_id: int, item_id: str) -> dict[str, Any]:
        row = await self._get_owned(tenant_id, item_id)
        data = item_to_dict(row, public_evidence=True)
        feedback_rows = (
            await self.db.execute(
                select(PersonalMemoryFeedback)
                .where(
                    PersonalMemoryFeedback.tenant_id == int(tenant_id),
                    PersonalMemoryFeedback.item_id == row.id,
                )
                .order_by(PersonalMemoryFeedback.created_at.desc())
                .limit(20)
            )
        ).scalars().all()
        data["feedback"] = [
            {
                "id": f.id,
                "signal": f.signal,
                "note": f.note,
                "source_kind": f.source_kind,
                "source_id": f.source_id,
                "created_at": _iso(f.created_at),
            }
            for f in feedback_rows
        ]
        return data

    async def resolve_conflict(
        self,
        tenant_id: int,
        conflict_id: str,
        *,
        actor: str,
        action: str,
        note: str = "",
    ) -> dict[str, Any]:
        """Resolve a contested item by id or conflict_group.

        action: keep_item (body winner), keep_new (higher version/id), keep_old,
        keep_both (both active), reject_all.
        """
        target = await self._get_owned(tenant_id, conflict_id)
        group = target.conflict_group or target.id
        rows = (
            await self.db.execute(
                select(PersonalMemoryItem)
                .where(
                    PersonalMemoryItem.tenant_id == int(tenant_id),
                    (PersonalMemoryItem.conflict_group == group)
                    | (PersonalMemoryItem.id == target.id),
                    PersonalMemoryItem.status.in_(("contested", "active", "candidate")),
                )
                .order_by(PersonalMemoryItem.created_at.asc(), PersonalMemoryItem.id.asc())
            )
        ).scalars().all()
        if not rows:
            raise HTTPException(status_code=404, detail="冲突不存在")
        winner = next((r for r in rows if r.id == target.id), rows[0])
        if action == "keep_item":
            winners = [winner]
        elif action == "keep_new":
            winners = [max(rows, key=lambda r: (r.created_at or now_utc(), r.version, r.id))]
        elif action == "keep_old":
            winners = [min(rows, key=lambda r: (r.created_at or now_utc(), r.id))]
        elif action == "keep_both":
            winners = list(rows)
        elif action == "reject_all":
            winners = []
        else:
            raise HTTPException(status_code=422, detail="冲突处理动作不合法")
        now = now_utc()
        winner_ids = {r.id for r in winners}
        for row in rows:
            if row.id in winner_ids:
                if row.status != "active":
                    row.status = "active"
                    row.review_status = "confirmed"
                    row.certified = True
                    row.certified_at = row.certified_at or now
                    row.conflict_note = (note or "冲突已裁决")[:500]
            else:
                row.status = "superseded" if winners else "rejected"
                row.superseded_by_id = winners[0].id if winners else None
                row.valid_until = row.valid_until or now
                row.conflict_note = (note or "冲突已裁决")[:500]
            row.version = int(row.version or 1) + 1
            row.updated_at = now
            await self._append_trace(
                tenant_id, actor=actor, op="resolve_conflict", item=row,
                extra={"action": action, "note": (note or "")[:200]},
            )
        await self.db.commit()
        return {
            "ok": True,
            "action": action,
            "active_ids": sorted(r.id for r in rows if r.status == "active"),
            "items": [item_to_dict(r) for r in rows],
        }

    async def list_conflicts(self, tenant_id: int) -> list[dict[str, Any]]:
        rows = (
            await self.db.execute(
                select(PersonalMemoryItem)
                .where(
                    PersonalMemoryItem.tenant_id == int(tenant_id),
                    PersonalMemoryItem.status == "contested",
                )
                .order_by(PersonalMemoryItem.updated_at.desc())
            )
        ).scalars().all()
        groups: dict[str, list[dict[str, Any]]] = {}
        for row in rows:
            key = row.conflict_group or row.id
            groups.setdefault(key, []).append(item_to_dict(row))
        return [{"id": gid, "items": items} for gid, items in groups.items()]

    async def export_data(self, tenant_id: int) -> dict[str, Any]:
        rows = (
            await self.db.execute(
                select(PersonalMemoryItem)
                .where(PersonalMemoryItem.tenant_id == int(tenant_id))
                .order_by(PersonalMemoryItem.created_at.asc(), PersonalMemoryItem.id.asc())
            )
        ).scalars().all()
        return {
            "format": "ametrine.memory.v1",
            "version": 1,
            "exported_at": now_utc().isoformat(),
            "tenant_id": int(tenant_id),
            "items": [item_to_dict(row, public_evidence=True) for row in rows],
        }

    async def import_data(
        self,
        tenant_id: int,
        data: dict[str, Any],
        *,
        actor: str = "import",
        dry_run: bool = True,
    ) -> dict[str, Any]:
        if not isinstance(data, dict) or data.get("format") != "ametrine.memory.v1":
            raise HTTPException(status_code=422, detail="记忆导出格式不支持")
        if int(data.get("version") or 0) != 1:
            raise HTTPException(status_code=422, detail="记忆导出版本不支持")
        items = data.get("items")
        if not isinstance(items, list):
            raise HTTPException(status_code=422, detail="记忆导出缺少 items 列表")
        summary = {"dry_run": dry_run, "valid": 0, "imported": 0, "rejected": 0, "errors": []}
        for raw in items[:2000]:
            if not isinstance(raw, dict):
                summary["rejected"] += 1
                continue
            try:
                mtype = normalize_type(raw.get("memory_type"))
                space = normalize_space(raw.get("space") or "user_core")
                text = str(raw.get("text") or "").strip()
                evidence = normalize_evidence(raw.get("evidence"))
                if not text or not evidence:
                    raise ValueError("缺少正文或证据")
                if looks_like_credential(text):
                    raise ValueError("凭据内容")
                summary["valid"] += 1
                if dry_run:
                    continue
                status = str(raw.get("status") or "active")
                if status not in ("active", "candidate", "withheld", "archived", "retracted"):
                    status = "active"
                # 导入内容默认 untrusted+tainted：active 也降为待审候选，用户收录/编辑后才可进入上下文。
                certified = bool(raw.get("certified"))
                review_status = "confirmed" if status == "active" else "pending"
                if status == "active":
                    status = "candidate"
                    review_status = "pending"
                    certified = False
                await self.create_item(
                    int(tenant_id),
                    actor=actor,
                    memory_type=mtype,
                    text=text,
                    space=space,
                    title=str(raw.get("title") or "")[:200],
                    summary=str(raw.get("summary") or "")[:500],
                    entity_key=raw.get("entity_key"),
                    evidence=evidence,
                    origin="imported",
                    status=status if status != "withheld" else "withheld",
                    review_status=review_status,
                    confidence=clamp(raw.get("confidence"), 0.7),
                    importance=raw.get("importance"),
                    pinned=bool(raw.get("pinned")),
                    certified=certified,
                    auto_accept_hours=None,
                    trace_op="import",
                    merge_duplicates=False,
                )
                summary["imported"] += 1
            except HTTPException as exc:
                summary["rejected"] += 1
                summary["errors"].append(str(exc.detail)[:100])
            except ValueError as exc:
                summary["rejected"] += 1
                summary["errors"].append(str(exc)[:100])
        return summary

    async def rebuild(self, tenant_id: int) -> dict[str, Any]:
        """Rebuild projection from ledger traces + legacy evidence rows."""
        from .service import PersonalService  # noqa: PLC0415

        service = PersonalService(self.db)
        rows = await service.payloads(tenant_id)
        items: dict[str, dict[str, Any]] = {}
        legacy_sources: dict[str, dict[str, Any]] = {}
        traces: list[dict[str, Any]] = []
        erased_ids: set[str] = set()
        for row in rows:
            kind = row.get("kind")
            prov = row.get("provenance") or {}
            if kind == "memory":
                if prov.get("memory_op") == "erase" and prov.get("memory_id"):
                    erased_ids.add(str(prov["memory_id"]))
                    continue
                snapshot = prov.get("snapshot")
                if isinstance(snapshot, dict) and snapshot.get("id"):
                    traces.append(snapshot)
                continue
            if kind in ("ask", "answer", "reply", "note"):
                legacy_sources[str(row.get("id"))] = row
        for snapshot in traces:
            items[str(snapshot["id"])] = dict(snapshot)
        for erased_id in erased_ids:
            items.pop(erased_id, None)
        # Legacy confirmed notes -> active preference/fact.
        for row in rows:
            prov = row.get("provenance") or {}
            kind = row.get("kind")
            if kind == "note" and prov.get("amy_confirmed") is True:
                self._legacy_item(items, tenant_id, row, memory_type="preference", origin="user_confirmed", erased_ids=erased_ids)
            elif kind == "pref":
                source = legacy_sources.get(str(prov.get("pref_of") or ""))
                if source:
                    self._legacy_item(items, tenant_id, source, memory_type="preference", origin="user_confirmed", erased_ids=erased_ids)
        # Legacy decisions (regex) -> active decision items where not retracted.
        closed = {}
        for row in rows:
            prov = row.get("provenance") or {}
            if row.get("kind") == "retract" and prov.get("retract_of"):
                closed[str(prov["retract_of"])] = "retracted"
            if row.get("kind") == "expiry" and prov.get("expiry_of"):
                closed.setdefault(str(prov["expiry_of"]), "expired")
        try:
            for lead in decision_mod.extract(rows, closed):
                if lead.get("status") != "active":
                    continue
                source = legacy_sources.get(str(lead.get("event_id")))
                if source is None:
                    continue
                digest = content_hash(
                    text=lead["excerpt"], memory_type="decision", space="user_core"
                )
                item_id = item_id_for(
                    tenant_id=int(tenant_id), content_hash_value=digest,
                    salt="legacy-decision-" + str(lead.get("event_id")),
                )
                source_prov = source.get("provenance") or {}
                if (
                    item_id not in items
                    and item_id not in erased_ids
                    and not source_prov.get("erased")
                    and str(source.get("text") or "") not in ("[已擦除]", "[memory:erased]")
                ):
                    items[item_id] = self._legacy_snapshot(
                        tenant_id=tenant_id,
                        item_id=item_id,
                        row=source,
                        memory_type="decision",
                        text=lead["excerpt"],
                        origin="imported",
                    )
        except Exception:  # noqa: BLE001 legacy regex should never break rebuild
            pass
        tenant_rows = (
            await self.db.execute(
                select(PersonalMemoryItem).where(
                    PersonalMemoryItem.tenant_id == int(tenant_id)
                )
            )
        ).scalars().all()
        existing_by_id = {str(r.id): r for r in tenant_rows}
        existing_ids = set(existing_by_id)
        # Restoring another tenant's ledger must never alias/overwrite rows owned by the
        # source tenant (item ids are content hashes). Remap colliding ids deterministically
        # for this tenant and rewrite references within the snapshot set.
        id_map: dict[str, str] = {}
        for item_id, snapshot in items.items():
            target_id = item_id
            if target_id not in existing_by_id:
                other = await self.db.get(PersonalMemoryItem, target_id)
                if other is not None and int(other.tenant_id) != int(tenant_id):
                    digest = str(snapshot.get("content_hash") or content_hash(
                        text=str(snapshot.get("text") or ""),
                        memory_type=str(snapshot.get("memory_type") or "fact"),
                        space=str(snapshot.get("space") or DEFAULT_SPACE),
                        entity_key=snapshot.get("entity_key"),
                    ))
                    target_id = item_id_for(
                        tenant_id=int(tenant_id),
                        content_hash_value=digest,
                        salt="restore:" + item_id,
                    )
                    while target_id in existing_by_id or (
                        await self.db.get(PersonalMemoryItem, target_id) is not None
                        and target_id not in existing_by_id
                    ):
                        target_id = item_id_for(
                            tenant_id=int(tenant_id),
                            content_hash_value=digest,
                            salt="restore:" + target_id,
                        )
            id_map[item_id] = target_id
        remapped_items: dict[str, dict[str, Any]] = {}
        for item_id, snapshot in items.items():
            target_id = id_map[item_id]
            snap = dict(snapshot)
            snap["id"] = target_id
            for key in ("supersedes_id", "superseded_by_id", "conflict_group"):
                ref = snap.get(key)
                if ref is not None and str(ref) in id_map:
                    snap[key] = id_map[str(ref)]
            remapped_items[target_id] = snap
        touched = 0
        for item_id, snapshot in remapped_items.items():
            row = existing_by_id.get(item_id)
            if row is None:
                row = PersonalMemoryItem(id=item_id, tenant_id=int(tenant_id))
                self.db.add(row)
            self._apply_snapshot(row, snapshot)
            touched += 1
        stale_ids = existing_ids - set(remapped_items)
        for item_id in stale_ids:
            row = existing_by_id.get(item_id)
            if row is not None:
                await self.db.delete(row)
        await self.db.commit()
        return {
            "tenant_id": int(tenant_id),
            "items": touched,
            "traces": len(traces),
            "removed": len(stale_ids),
            "remapped": sum(1 for a, b in id_map.items() if a != b),
        }

    def _legacy_item(
        self, items: dict[str, dict[str, Any]], tenant_id: int, row: dict[str, Any],
        *, memory_type: str, origin: str, erased_ids: set[str] | None = None
    ) -> None:
        row_prov = row.get("provenance") or {}
        if row_prov.get("erased") or str(row.get("text") or "") in ("[已擦除]", "[memory:erased]"):
            return
        digest = content_hash(
            text=str(row.get("text") or ""), memory_type=memory_type, space="user_core"
        )
        item_id = item_id_for(
            tenant_id=int(tenant_id),
            content_hash_value=digest,
            salt="legacy-" + str(row.get("id")),
        )
        if erased_ids and item_id in erased_ids:
            return
        if item_id not in items:
            items[item_id] = self._legacy_snapshot(
                tenant_id=int(tenant_id),
                item_id=item_id,
                row=row,
                memory_type=memory_type,
                text=str(row.get("text") or ""),
                origin=origin,
            )

    @staticmethod
    def _legacy_snapshot(
        *, tenant_id: int, item_id: str, row: dict[str, Any], memory_type: str,
        text: str, origin: str
    ) -> dict[str, Any]:
        occurred = row.get("occurred_at")
        now_iso = _iso(now_utc())
        digest = content_hash(text=text, memory_type=memory_type, space="user_core")
        return {
            "id": item_id,
            "tenant_id": tenant_id,
            "space": "user_core",
            "memory_type": memory_type,
            "status": "active",
            "review_status": "confirmed" if origin == "user_confirmed" else "pending",
            "origin": origin,
            "trust_level": classify_trust(origin, [])[0],
            "tainted": classify_trust(origin, [])[1],
            "title": "",
            "text": text,
            "summary": text[:160],
            "entity_key": None,
            "evidence": [
                {
                    "source_kind": "ledger",
                    "source_id": str(row.get("id") or ""),
                    "quote": text[:500],
                    "quote_hash": "",
                }
            ],
            "valid_from": occurred,
            "valid_until": None,
            "observed_at": occurred,
            "recorded_at": row.get("recorded_at") or now_iso,
            "confidence": 0.9 if origin == "user_confirmed" else 0.7,
            "importance": TYPE_IMPORTANCE.get(memory_type, 0.6),
            "decay_class": decay_class_for(memory_type),
            "use_count": 0,
            "cited_count": 0,
            "last_used_at": None,
            "pinned": False,
            "certified": origin == "user_confirmed",
            "certified_at": now_iso if origin == "user_confirmed" else None,
            "supersedes_id": None,
            "superseded_by_id": None,
            "conflict_group": None,
            "conflict_note": None,
            "due_at": None,
            "review_due_at": None,
            "auto_accept_at": None,
            "content_hash": digest,
            "version": 1,
            "created_at": row.get("occurred_at") or now_iso,
            "updated_at": now_iso,
        }

    @staticmethod
    def _apply_snapshot(row: PersonalMemoryItem, snap: dict[str, Any]) -> None:
        for key in (
            "space", "memory_type", "status", "review_status", "origin", "title", "text",
            "summary", "entity_key", "confidence", "importance", "decay_class",
            "use_count", "cited_count", "pinned", "certified", "supersedes_id",
            "superseded_by_id", "conflict_group", "conflict_note", "content_hash", "version",
        ):
            if key in snap:
                setattr(row, key, snap[key])
        row.evidence = snap.get("evidence") or []
        if "trust_level" in snap and "tainted" in snap:
            row.trust_level = snap.get("trust_level") or "caution"
            row.tainted = bool(snap.get("tainted"))
        else:
            fallback_trust, fallback_tainted = classify_trust(
                snap.get("origin"), row.evidence
            )
            row.trust_level = fallback_trust
            row.tainted = fallback_tainted
        for key in (
            "valid_from", "valid_until", "observed_at", "recorded_at", "last_used_at",
            "certified_at", "due_at", "review_due_at", "auto_accept_at", "created_at", "updated_at",
        ):
            if key in snap:
                setattr(row, key, _dt(snap.get(key)))

    async def tenant_for_user(self, user: User) -> int:
        from .service import PersonalService  # noqa: PLC0415

        return await PersonalService(self.db).tenant_id(user)

    async def current_tenant_for_user(self, user: User) -> int:
        membership = await self.db.scalar(
            select(TenantMember.tenant_id)
            .join(Tenant, Tenant.id == TenantMember.tenant_id)
            .where(TenantMember.user_id == user.id, Tenant.mode == "personal")
            .limit(1)
        )
        if membership is not None:
            return int(membership)
        return await self.tenant_for_user(user)
