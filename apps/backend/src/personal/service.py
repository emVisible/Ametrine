from __future__ import annotations

from collections.abc import Iterable
from datetime import date, datetime

from fastapi import Depends, HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.client import get_relation_db
from src.models import (Collection, Database, Document, DocumentChunk,
                        PersonalHouse, PersonalJob, PersonalLedger, Tenant,
                        TenantMember, User)

from .canonical import FIELDS, GMT8, ZERO, iso, line_hash, to_gmt8
from src.user.permissions.service import accessible_database_ids
from src.user.quota import is_unlimited, usage_by_user

from .context import compose, recall as recall_pack
from . import aliases as alias_mod
from . import brief as brief_mod
from . import day as day_mod
from . import decisions as decision_mod
from . import digest as digest_mod
from . import now as now_mod
from . import ontology as ontology_mod
from . import periods as period_mod
from . import replay as replay_mod
from . import resolve as resolve_mod
from . import snapshots as snapshot_mod
from . import vector as vector_mod
from .dto import (PersonalActionIn, PersonalBulkIn, PersonalKeepIn,
                  PersonalLedgerIn, PersonalQuotaIn, PersonalResolveIn,
                  PersonalSettingsIn)
from .memory import corrections, survey
from .typed import memory_spaces_for_companion


class PersonalService:
    def __init__(self, relation_db: AsyncSession):
        self.relation_db = relation_db

    async def _personal_tenant_id(self, user: User) -> int | None:
        tid = getattr(user, "personal_tenant_id", None)
        if tid is not None:
            return int(tid)
        tid = await self.relation_db.scalar(
            select(TenantMember.tenant_id)
            .join(Tenant, Tenant.id == TenantMember.tenant_id)
            .where(
                TenantMember.user_id == user.id,
                Tenant.mode == "personal",
            )
            .order_by(TenantMember.id.asc())
            .limit(1)
        )
        if tid is not None:
            return int(tid)
        active = getattr(user, "tenant_id", None)
        if active is not None:
            active_tenant = await self.relation_db.get(Tenant, int(active))
            if active_tenant is not None and active_tenant.mode == "personal":
                return int(active)
        return None

    async def tenant_id(self, user: User) -> int:
        tid = await self._personal_tenant_id(user)
        if not tid:
            active = getattr(user, "tenant_id", None)
            if active is not None:
                active_tenant = await self.relation_db.get(Tenant, int(active))
                if active_tenant is not None and active_tenant.mode != "personal":
                    raise HTTPException(
                        status_code=status.HTTP_403_FORBIDDEN,
                        detail="当前租户不是个人空间，个人账本不可用",
                    )
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="当前账号没有绑定个人租户，个人账本不可用",
            )
        tenant = await self.relation_db.get(Tenant, tid)
        if tenant is None:
            raise HTTPException(status_code=404, detail="租户不存在")
        if tenant.mode != "personal":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="当前租户不是个人空间，个人账本不可用",
            )
        return int(tid)

    async def _lock_ledger_tenant(self, tenant_id: int) -> None:
        """Serialize ledger appends with manual erasure re-chaining."""
        await self.relation_db.execute(
            select(Tenant.id)
            .where(Tenant.id == int(tenant_id))
            .with_for_update()
        )

    async def _last(self, tenant_id: int) -> PersonalLedger | None:
        result = await self.relation_db.execute(
            select(PersonalLedger)
            .where(PersonalLedger.tenant_id == tenant_id)
            .order_by(PersonalLedger.seq.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def payloads(self, tenant_id: int, *, limit: int | None = None,
                       before: int | None = None, newest: bool = False,
                       human_only: bool = False) -> list[dict]:
        order = (PersonalLedger.seq.desc() if newest
                 else PersonalLedger.seq.asc())
        query = (select(PersonalLedger)
                 .where(PersonalLedger.tenant_id == tenant_id)
                 .order_by(order))
        if before is not None:
            query = query.where(PersonalLedger.seq < before)
        if human_only:
            # Internal memory projection traces carry snapshots of past states (including
            # forgotten text); they are never part of the human-visible ledger listing.
            query = query.where(PersonalLedger.kind.not_in(
                ("label", "retract", "expiry", "day", "diary", "pref", "memory")))
        if limit is not None:
            query = query.limit(limit)
        result = await self.relation_db.execute(query)
        return [row.payload for row in result.scalars().all()]

    async def admin_overview(self) -> list[dict]:
        tenants = (await self.relation_db.execute(
            select(Tenant.id, Tenant.name).where(Tenant.mode == "personal")
            .order_by(Tenant.name))).all()
        users = (await self.relation_db.execute(
            select(User.id, User.name, User.email, User.is_active,
                   User.personal_tenant_id.label("tenant_id"),
                   User.daily_token_limit, User.monthly_token_limit)
            .where(User.personal_tenant_id.is_not(None)))).all()
        counts = {row[0]: row[1] for row in (await self.relation_db.execute(
            select(PersonalLedger.tenant_id, func.count()).group_by(
                PersonalLedger.tenant_id))).all()}
        speech = {row[0]: row[1] for row in (await self.relation_db.execute(
            select(PersonalLedger.tenant_id, func.count()).where(
                PersonalLedger.kind.in_(("ask", "answer", "reply"))).group_by(
                PersonalLedger.tenant_id))).all()}
        last = {row[0]: row[1] for row in (await self.relation_db.execute(
            select(PersonalLedger.tenant_id, func.max(PersonalLedger.occurred_at))
            .group_by(PersonalLedger.tenant_id))).all()}
        daily = await usage_by_user(self.relation_db, "day")
        monthly = await usage_by_user(self.relation_db, "month")
        total = await usage_by_user(self.relation_db, "all")
        by_tenant: dict[int, list] = {}
        for row in users:
            by_tenant.setdefault(row.tenant_id, []).append(row)
        out = []
        for tenant_id, name in tenants:
            owner = (by_tenant.get(tenant_id) or [None])[0]
            if owner is None:
                out.append({"tenant_id": tenant_id, "tenant": name, "user": None,
                            "ledger_rows": counts.get(tenant_id, 0),
                            "speech_rows": speech.get(tenant_id, 0),
                            "last_at": None, "usage": None})
                continue
            out.append({
                "tenant_id": tenant_id, "tenant": name,
                "user": {"id": owner.id, "name": owner.name,
                         "email": owner.email, "is_active": owner.is_active},
                "ledger_rows": counts.get(tenant_id, 0),
                "speech_rows": speech.get(tenant_id, 0),
                "last_at": last.get(tenant_id),
                "usage": {"daily": daily.get(owner.id, 0),
                          "monthly": monthly.get(owner.id, 0),
                          "total": total.get(owner.id, 0),
                          "daily_limit": owner.daily_token_limit,
                          "monthly_limit": owner.monthly_token_limit,
                          "daily_unlimited": is_unlimited(owner.daily_token_limit),
                          "monthly_unlimited": is_unlimited(owner.monthly_token_limit)},
            })
        return out

    async def update_quota(self, user_id: int, body: PersonalQuotaIn) -> dict:
        user = await self.relation_db.get(User, user_id)
        if user is None:
            raise HTTPException(status_code=404, detail="用户不存在")
        tid = await self._personal_tenant_id(user)
        tenant = await self.relation_db.get(Tenant, tid) if tid else None
        if tenant is None or tenant.mode != "personal":
            raise HTTPException(status_code=422, detail="目标用户不属于个人租户")
        user.daily_token_limit = body.daily_token_limit
        user.monthly_token_limit = body.monthly_token_limit
        await self.relation_db.commit()
        return {"user_id": user.id,
                "daily_token_limit": user.daily_token_limit,
                "monthly_token_limit": user.monthly_token_limit,
                "daily_unlimited": is_unlimited(user.daily_token_limit),
                "monthly_unlimited": is_unlimited(user.monthly_token_limit)}

    async def _ensure_personal_membership(self, tenant_id: int, user_id: int) -> None:
        existing = (await self.relation_db.execute(
            select(TenantMember).where(
                TenantMember.tenant_id == tenant_id,
                TenantMember.user_id == user_id,
            )
        )).scalar_one_or_none()
        if existing is None:
            self.relation_db.add(
                TenantMember(
                    tenant_id=tenant_id,
                    user_id=user_id,
                    role="owner",
                    clearance="restricted",
                )
            )
        else:
            if existing.role != "owner":
                existing.role = "owner"
            existing.clearance = "restricted"

    async def bootstrap(self, user_id: int) -> dict:
        user = await self.relation_db.get(User, user_id)
        if user is None:
            raise HTTPException(status_code=404, detail="用户不存在")
        personal_id = getattr(user, "personal_tenant_id", None)
        if personal_id:
            tenant = await self.relation_db.get(Tenant, personal_id)
            if tenant is not None and tenant.mode == "personal":
                await self._ensure_personal_membership(tenant.id, user.id)
                await self.relation_db.commit()
                return {"created": False, "tenant_id": tenant.id, "mode": tenant.mode}
        tenant = (await self.relation_db.execute(
            select(Tenant).where(Tenant.name == f"personal-{user_id}")
        )).scalar_one_or_none()
        created = tenant is None
        if tenant is None:
            tenant = Tenant(name=f"personal-{user_id}", mode="personal")
            self.relation_db.add(tenant)
            await self.relation_db.flush()
        user.personal_tenant_id = tenant.id
        await self._ensure_personal_membership(tenant.id, user.id)
        await self.relation_db.commit()
        return {"created": created, "tenant_id": tenant.id, "mode": tenant.mode}

    async def settings(self, user_id: int) -> dict:
        user = await self.relation_db.get(User, user_id)
        if user is None:
            raise HTTPException(status_code=404, detail="用户不存在")
        person = (user.preferences or {}).get("personal") or {}
        return {"actor": str(person.get("actor") or "哥哥"),
                "timezone": str(person.get("timezone") or "Asia/Shanghai")}

    async def update_settings(self, user_id: int, body: PersonalSettingsIn) -> dict:
        from zoneinfo import ZoneInfo
        try:
            ZoneInfo(body.timezone)
        except Exception as exc:
            raise HTTPException(status_code=422, detail=f"时区不合法：{exc}")
        user = await self.relation_db.get(User, user_id)
        if user is None:
            raise HTTPException(status_code=404, detail="用户不存在")
        prefs = dict(user.preferences or {})
        prefs["personal"] = {"actor": body.actor.strip() or "哥哥",
                             "timezone": body.timezone}
        user.preferences = prefs
        await self.relation_db.commit()
        return {"actor": prefs["personal"]["actor"],
                "timezone": prefs["personal"]["timezone"]}

    async def actor_name(self, user: User) -> str:
        person = (user.preferences or {}).get("personal") or {}
        return str(person.get("actor") or "哥哥")

    async def by_id(self, tenant_id: int, event_id: str) -> dict | None:
        result = await self.relation_db.execute(
            select(PersonalLedger)
            .where(PersonalLedger.tenant_id == tenant_id,
                   PersonalLedger.id == event_id)
            .limit(1)
        )
        row = result.scalar_one_or_none()
        return row.payload if row else None

    async def append(self, tenant_id: int, dto: PersonalLedgerIn) -> dict:
        return await self._append(
            tenant_id, text=dto.text, actor=dto.actor, kind=dto.kind,
            source=dto.source, provenance=dto.provenance, at=dto.at,
            session_id=dto.session_id)

    async def _append(self, tenant_id: int, *, text: str, actor: str,
                      kind: str, source: str = "live",
                      provenance: dict | None = None,
                      at: datetime | None = None,
                      session_id: str | None = None,
                      commit: bool = True) -> dict:
        text = text.strip()
        if not text:
            raise HTTPException(status_code=422, detail="空话不写进账本")
        await self._lock_ledger_tenant(tenant_id)
        last = await self._last(tenant_id)
        if last and last.text.strip() == text and last.actor == actor:
            age = (datetime.now(GMT8) - to_gmt8(last.recorded_at)).total_seconds()
            if -5 <= age <= 30:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"与上一条（{last.id}）重复，30 秒内不写第二遍",
                )
        seq = (last.seq + 1) if last else 1
        prev = last.hash if last else ZERO
        occurred = to_gmt8(at) if at else datetime.now(GMT8)
        recorded = datetime.now(GMT8)
        day = occurred.date().isoformat()
        body = {
            "origin": "amy/api",
            "session_id": session_id or f"personal-{day}",
            "archive_date": day,
            "live": True,
            **(provenance or {}),
        }
        row = {
            "v": 1, "seq": seq, "id": f"ev-{seq:06d}",
            "occurred_at": iso(occurred), "recorded_at": iso(recorded),
            "actor": actor, "source": source, "kind": kind, "text": text,
            "valid_from": iso(occurred), "valid_until": None,
            "provenance": body, "prev": prev,
        }
        row["hash"] = line_hash(row)
        self.relation_db.add(self._model(tenant_id, row))
        if commit:
            await self.relation_db.commit()
        else:
            await self.relation_db.flush()
        return row

    def _model(self, tenant_id: int, row: dict) -> PersonalLedger:
        return PersonalLedger(
            tenant_id=tenant_id, seq=row["seq"], id=row["id"],
            prev=row["prev"], hash=row["hash"],
            occurred_at=to_gmt8(row["occurred_at"]),
            recorded_at=to_gmt8(row["recorded_at"]),
            actor=row["actor"], source=row["source"], kind=row["kind"],
            text=row["text"], valid_from=to_gmt8(row["valid_from"]),
            valid_until=to_gmt8(row["valid_until"]) if row.get("valid_until") else None,
            provenance=row.get("provenance") or {}, payload=row,
        )

    async def append_payloads(self, tenant_id: int,
                              rows: Iterable[dict]) -> dict:
        """Import rows that already carry seq/prev/hash, never inventing them."""
        batch = list(rows)
        if not batch:
            return {"imported": 0, "tail": None}
        for row in batch:
            missing = [key for key in FIELDS if key not in row]
            if missing:
                raise ValueError(f"{row.get('id', '?')} 缺字段：{missing}")
            if line_hash(row) != row.get("hash"):
                raise ValueError(f"{row.get('id', '?')} 的 hash 与内容不一致")
        first = batch[0]
        await self._lock_ledger_tenant(tenant_id)
        last = await self._last(tenant_id)
        expected_seq = (last.seq + 1) if last else 1
        expected_prev = last.hash if last else ZERO
        for row in batch:
            if row["seq"] != expected_seq or row["prev"] != expected_prev:
                raise ValueError(f"{row['id']} 不在链上：期望 seq={expected_seq}")
            expected_seq += 1
            expected_prev = row["hash"]
        self.relation_db.add_all([self._model(tenant_id, row) for row in batch])
        await self.relation_db.commit()
        return {"imported": len(batch), "tail": batch[-1]["hash"],
                "first": first["id"], "last": batch[-1]["id"]}

    async def verify(self, tenant_id: int) -> dict:
        rows = await self.payloads(tenant_id)
        errors: list[str] = []
        prev = ZERO
        for index, row in enumerate(rows, 1):
            if row.get("seq") != index:
                errors.append(f"seq {row.get('seq')} 期望 {index}")
            if row.get("prev") != prev:
                errors.append(f"{row.get('id')} prev 不匹配")
            if line_hash(row) != row.get("hash"):
                errors.append(f"{row.get('id')} hash 不匹配")
            prev = row.get("hash") or ZERO
        return {"verdict": "ledger_ok" if not errors else "BROKEN",
                "rows": len(rows), "tail": prev if rows else None,
                "errors": errors[:20]}

    async def memory(self, tenant_id: int, today: date | None = None) -> dict:
        return survey(await self.payloads(tenant_id), today=today)

    async def keep(self, tenant_id: int, body: PersonalKeepIn,
                   actor: str) -> dict:
        rows = await self.payloads(tenant_id)
        target = next((row for row in rows if row.get("id") == body.event_id), None)
        if target is None:
            raise HTTPException(status_code=404, detail="这句原话不在账本里")
        if target.get("kind") not in ("ask", "answer", "reply", "note"):
            raise HTTPException(status_code=422, detail="只能留下人说的话或确认过的记忆")
        for row in rows:
            prov = row.get("provenance") or {}
            if row.get("kind") == "pref" and prov.get("pref_of") == body.event_id:
                return {"kept": True, "existing": row.get("id"),
                        "event_id": body.event_id}
        trace = await self.append(tenant_id, PersonalLedgerIn(
            text=f"[pref] {body.event_id}", actor=actor, kind="pref",
            source="amy", provenance={"pref_of": body.event_id,
                                       "why": body.why}))
        return {"kept": True, "trace": trace["id"], "event_id": body.event_id}

    async def ontology(self, tenant_id: int) -> dict:
        return ontology_mod.build(await self.payloads(tenant_id))

    async def aliases(self, tenant_id: int) -> dict:
        return alias_mod.extract(await self.payloads(tenant_id))

    async def resolve(self, tenant_id: int, body: PersonalResolveIn) -> dict:
        rows = await self.payloads(tenant_id)
        if body.event_id:
            return resolve_mod.resolve_event(rows, body.event_id, phrase=body.phrase)
        if not body.text:
            raise HTTPException(status_code=422, detail="给 event_id 或 text")
        return resolve_mod.resolve_text(rows, body.text, actor=body.actor,
                                        at=body.at.isoformat() if body.at else None,
                                        session=body.session)

    async def _action(self, tenant_id: int, body: PersonalActionIn, kind: str,
                      actor: str) -> dict:
        rows = await self.payloads(tenant_id)
        target = next((row for row in rows if row.get("id") == body.event_id), None)
        if target is None:
            raise HTTPException(status_code=404, detail="这句原话不在账本里")
        if target.get("kind") not in ("ask", "answer", "reply", "note"):
            raise HTTPException(status_code=422, detail="只能对原话做撤回或失效")
        key = f"{kind}_of"
        for row in rows:
            prov = row.get("provenance") or {}
            if row.get("kind") == kind and prov.get(key) == body.event_id:
                return {"ok": True, "existing": row.get("id"),
                        "event_id": body.event_id, "kind": kind}
        if kind == "expiry" and any(
            row.get("kind") == "retract"
            and (row.get("provenance") or {}).get("retract_of") == body.event_id
            for row in rows
        ):
            raise HTTPException(status_code=409, detail="已撤回的原话不再标失效")
        trace = await self._append(
            tenant_id, text=f"[{kind}] {body.event_id}", actor=actor,
            kind=kind, source="amy",
            provenance={key: body.event_id, "reason": body.reason.strip()})
        return {"ok": True, "trace": trace["id"], "event_id": body.event_id,
                "kind": kind}

    async def retract(self, tenant_id: int, body: PersonalActionIn,
                      actor: str) -> dict:
        return await self._action(tenant_id, body, "retract", actor)

    async def expire(self, tenant_id: int, body: PersonalActionIn,
                     actor: str) -> dict:
        return await self._action(tenant_id, body, "expiry", actor)

    async def decisions(self, tenant_id: int) -> list[dict]:
        rows = await self.payloads(tenant_id)
        return decision_mod.extract(rows, corrections(rows))

    async def document_search(self, user_id: int, query: str,
                              limit: int = 30) -> list[dict]:
        text = query.strip()
        if not text:
            return []
        readable = await accessible_database_ids(self.relation_db, user_id)
        if readable is not None and not readable:
            return []
        escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        query_stmt = (
            select(DocumentChunk, Document, Collection, Database)
            .join(Document, Document.id == DocumentChunk.doc_id)
            .join(Collection, Collection.id == Document.collection_id)
            .join(Database, Database.id == Collection.database_id)
            .where(DocumentChunk.enabled.is_(True),
                   DocumentChunk.content.ilike(f"%{escaped}%", escape="\\"))
            .order_by(Document.created_at.desc(), DocumentChunk.id)
            .limit(limit)
        )
        if readable is not None:
            query_stmt = query_stmt.where(Database.id.in_(readable))
        result = await self.relation_db.execute(query_stmt)
        out = []
        for chunk, document, collection, database in result.all():
            text_body = " ".join((chunk.content or "").split())
            out.append({
                "type": "passage", "id": f"passage:{document.id}:{chunk.id}",
                "document_id": str(document.id), "title": document.title,
                "collection": collection.name, "database": database.name,
                "text": text_body[:700], "excerpt": text_body[:200],
            })
        return out

    async def house_events(self, tenant_id: int, *, q: str = "",
                           actor: str = "", limit: int = 50,
                           offset: int = 0) -> dict:
        data = await self.house(tenant_id)
        if data is None:
            return {"total": 0, "items": [], "limit": limit, "offset": offset}
        rows = list(data.get("events") or [])
        needle = q.strip().casefold()
        if actor.strip():
            rows = [row for row in rows if row.get("actor") == actor.strip()]
        if needle:
            rows = [row for row in rows
                    if needle in (row.get("text") or "").casefold()]
        total = len(rows)
        return {"total": total, "limit": limit, "offset": offset,
                "items": list(reversed(rows))[offset:offset + limit]}

    async def create_snapshot(self, tenant_id: int) -> dict:
        return snapshot_mod.create(tenant_id, await self.payloads(tenant_id),
                                   await self.house(tenant_id))

    async def snapshots(self, tenant_id: int) -> list[dict]:
        return snapshot_mod.listing(tenant_id)

    def snapshot_path(self, tenant_id: int, name: str):
        return snapshot_mod.path_for(tenant_id, name)

    async def rebuild(self, tenant_id: int) -> dict:
        from time import perf_counter
        from . import aliases as alias_mod
        from . import ontology as ontology_mod
        from .memory import speech, survey
        started = perf_counter()
        rows = await self.payloads(tenant_id)
        graph = ontology_mod.build(rows)
        return {
            "ok": True, "rows": len(rows),
            "speech": sum(1 for row in rows if speech(row)),
            "memory": survey(rows)["counts"],
            "decisions": len(decision_mod.extract(rows, corrections(rows))),
            "aliases": len(alias_mod.extract(rows)["aliases"]),
            "entities": graph["counts"]["entities"],
            "tail": rows[-1].get("hash") if rows else "",
            "ms": round((perf_counter() - started) * 1000),
        }

    async def utterance(self, tenant_id: int, dto: PersonalLedgerIn,
                        actor: str) -> dict:
        rows = await self.payloads(tenant_id)
        before = ontology_mod.build(rows)
        resolution = resolve_mod.resolve_text(
            rows, dto.text, actor=actor,
            at=dto.at.isoformat() if dto.at else None,
            session=dto.session_id)
        row = await self.append(tenant_id, dto)
        after = ontology_mod.build(await self.payloads(tenant_id))
        return {
            "row": row,
            "resolution": resolution,
            "brief": brief_mod.compose(
                resolution, event_id=row["id"],
                entities_before=before["counts"]["entities"],
                entities_after=after["counts"]["entities"],
                digest_before=before["content_digest"],
                digest_after=after["content_digest"]),
        }

    async def now(self, tenant_id: int) -> dict:
        return now_mod.snapshot(await self.payloads(tenant_id))

    async def replay(self, tenant_id: int) -> dict:
        return replay_mod.collect(await self.payloads(tenant_id))

    async def day(self, tenant_id: int, day_str: str | None = None) -> dict:
        return day_mod.collect(await self.payloads(tenant_id),
                               await self.house(tenant_id), day_str)

    async def digest(self, tenant_id: int, level: str, key: str) -> dict:
        return digest_mod.of(await self.payloads(tenant_id), level, key)

    async def digest_span(self, tenant_id: int, text: str) -> dict | None:
        rows = await self.payloads(tenant_id)
        span = digest_mod.parse_span(text, rows)
        return digest_mod.of_span(rows, span) if span else None

    async def house(self, tenant_id: int) -> dict | None:
        row = (await self.relation_db.execute(
            select(PersonalHouse).where(PersonalHouse.tenant_id == tenant_id)
        )).scalar_one_or_none()
        return row.data if row else None

    async def archive(self, tenant_id: int, *, q: str = "",
                      actor: str = "", limit: int = 50,
                      offset: int = 0) -> dict:
        rows = await self.payloads(tenant_id, human_only=True)
        needle = q.strip().casefold()
        if actor.strip():
            rows = [row for row in rows if row.get("actor") == actor.strip()]
        if needle:
            rows = [row for row in rows
                    if needle in (row.get("text") or "").casefold()]
        total = len(rows)
        newest = list(reversed(rows))[offset:offset + limit]
        return {"total": total, "limit": limit, "offset": offset,
                "items": newest}

    async def bulk(self, tenant_id: int, body: PersonalBulkIn,
                   actor: str, kind: str = "bulk") -> dict:
        job = PersonalJob(tenant_id=tenant_id, kind=kind, status="running",
                          meta={"source": body.source, "items": len(body.items)})
        self.relation_db.add(job)
        await self.relation_db.commit()
        try:
            rows = []
            for item in body.items:
                rows.append(await self._append(
                    tenant_id, text=item.text,
                    actor=item.actor or actor, kind=item.kind,
                    source=body.source, at=item.at,
                    session_id=item.session or body.session, commit=False))
            await self.relation_db.commit()
            job.status = "done"
            job.rows = len(rows)
            job.finished_at = datetime.now(GMT8)
            await self.relation_db.commit()
            return {"ok": True, "job": job.id, "rows": len(rows),
                    "first": rows[0]["id"] if rows else None,
                    "last": rows[-1]["id"] if rows else None,
                    "tail": rows[-1]["hash"] if rows else None}
        except Exception as exc:  # noqa: BLE001
            await self.relation_db.rollback()
            job = await self.relation_db.get(PersonalJob, job.id)
            if job is not None:
                job.status = "failed"
                job.error = f"{type(exc).__name__}: {exc}"[:500]
                job.finished_at = datetime.now(GMT8)
                await self.relation_db.commit()
            raise HTTPException(status_code=422,
                                detail=f"批量写入失败：{type(exc).__name__}") from exc

    async def jobs(self, tenant_id: int, limit: int = 50) -> list[dict]:
        rows = (await self.relation_db.execute(
            select(PersonalJob).where(PersonalJob.tenant_id == tenant_id)
            .order_by(PersonalJob.id.desc()).limit(limit)
        )).scalars().all()
        return [{"id": row.id, "kind": row.kind, "status": row.status,
                 "rows": row.rows, "error": row.error,
                 "requested_at": row.requested_at,
                 "finished_at": row.finished_at, "meta": row.meta}
                for row in rows]

    async def audit(self, tenant_id: int, limit: int = 100) -> dict:
        rows = await self.payloads(tenant_id)
        traces = await self.traces(tenant_id, limit=500)
        replay = replay_mod.collect(rows)
        return {"total": len(traces), "items": traces[:limit],
                "verdict": replay["verdict"], "tail": replay["tail"],
                "errors": replay["errors"]}

    async def traces(self, tenant_id: int, limit: int = 100) -> list[dict]:
        rows = await self.payloads(tenant_id)
        kinds = {"label", "retract", "expiry", "pref"}
        out = []
        for row in rows:
            if row.get("kind") not in kinds:
                continue
            prov = row.get("provenance") or {}
            kind = row["kind"]
            target = (prov.get(f"{kind}_of") or prov.get("label_of")
                      or prov.get("pref_of"))
            out.append({
                "id": row["id"], "kind": kind, "actor": row["actor"],
                "at": row["occurred_at"], "target": target,
                "reason": str(prov.get("reason") or prov.get("why")
                              or prov.get("sitting") or ""),
            })
        return list(reversed(out))[:limit]

    async def vector_search(self, user_id: int, query: str,
                            limit: int = 20) -> dict:
        return await vector_mod.search(self.relation_db, user_id, query, limit)

    async def search(self, tenant_id: int, query: str, limit: int = 30) -> list[dict]:
        text = query.strip()
        if not text:
            return []
        escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        result = await self.relation_db.execute(
            select(PersonalLedger)
            .where(PersonalLedger.tenant_id == tenant_id,
                   PersonalLedger.kind.not_in(
                       ("label", "retract", "expiry", "day", "diary", "pref", "memory")),
                   PersonalLedger.text.ilike(f"%{escaped}%", escape="\\"))
            .order_by(PersonalLedger.occurred_at.desc())
            .limit(limit)
        )
        return [row.payload for row in result.scalars().all()]

    async def _period_rows(self, tenant_id: int) -> list[dict]:
        rows = await self.payloads(tenant_id, human_only=True)
        return [{"id": row["id"], "seq": row["seq"],
                 "occurred_at": to_gmt8(row["occurred_at"]),
                 "actor": row["actor"], "kind": row["kind"],
                 "text": row["text"], "provenance": row.get("provenance") or {}}
                for row in rows]

    async def periods(self, tenant_id: int, level: str) -> list[dict]:
        return period_mod.list_periods(await self._period_rows(tenant_id), level)

    async def period(self, tenant_id: int, level: str, key: str) -> dict | None:
        start, end = period_mod.period_range(key, level)
        rows = await self._period_rows(tenant_id)
        items = period_mod.catalog(rows, start, end)
        if not items:
            return None
        return {"level": level, "period_key": key, "start_date": start,
                "end_date": end, "item_count": len(items),
                "content_digest": period_mod.digest([item["id"] for item in items]),
                "parent_keys": period_mod.parent_keys(key, level),
                "catalog": items, "source_ids": [item["id"] for item in items]}

    async def _has_memory_core_history(self, tenant_id: int) -> bool:
        """Once a tenant has memory-core traces, never fall back to raw legacy ledger."""
        row = await self.relation_db.scalar(
            select(PersonalLedger.id).where(
                PersonalLedger.tenant_id == int(tenant_id),
                PersonalLedger.kind == "memory",
            ).limit(1)
        )
        return row is not None

    async def context_for(
        self, user: User, today: date | None = None, *,
        companion_id: str | None = "amy",
    ) -> dict:
        """Personal context is automatic; memory digest when projected, legacy fallback."""
        tid = await self._personal_tenant_id(user)
        if not tid:
            return {"prompt": "", "references": [], "event_ids": []}
        tenant = await self.relation_db.get(Tenant, tid)
        if tenant is None or tenant.mode != "personal":
            return {"prompt": "", "references": [], "event_ids": []}
        from .retrieval import memory_digest  # noqa: PLC0415

        from src.models import PersonalMemoryItem  # noqa: PLC0415

        spaces = memory_spaces_for_companion(companion_id)
        active_count = int(
            await self.relation_db.scalar(
                select(func.count())
                .select_from(PersonalMemoryItem)
                .where(
                    PersonalMemoryItem.tenant_id == tenant.id,
                    PersonalMemoryItem.status == "active",
                    PersonalMemoryItem.space.in_(spaces),
                )
            )
            or 0
        )
        if active_count or await self._has_memory_core_history(tenant.id):
            digest = await memory_digest(self.relation_db, tenant.id, spaces=spaces)
            return {
                "prompt": digest.get("prompt") or "",
                "references": digest.get("references") or [],
                "event_ids": digest.get("event_ids") or [],
                "memory_ids": [it.get("id") for it in digest.get("items") or [] if it.get("id")],
                "version": digest.get("version") or "empty",
            }
        return compose(await self.payloads(tenant.id), today=today)

    async def recall(
        self, user: User, query: str, *, limit: int = 6,
        today: date | None = None, companion_id: str | None = "amy",
    ) -> dict:
        """Goal-scoped memory recall; new projected recall when available, legacy fallback."""
        tid = await self._personal_tenant_id(user)
        if not tid:
            return {"items": [], "prompt": "", "references": [], "event_ids": []}
        tenant = await self.relation_db.get(Tenant, tid)
        if tenant is None or tenant.mode != "personal":
            return {"items": [], "prompt": "", "references": [], "event_ids": []}
        from src.models import PersonalMemoryItem  # noqa: PLC0415
        from .retrieval import recall_v2  # noqa: PLC0415

        spaces = memory_spaces_for_companion(companion_id)
        projected = int(
            await self.relation_db.scalar(
                select(func.count())
                .select_from(PersonalMemoryItem)
                .where(
                    PersonalMemoryItem.tenant_id == tenant.id,
                    PersonalMemoryItem.status.in_(("active", "candidate", "contested")),
                    PersonalMemoryItem.space.in_(spaces),
                )
            )
            or 0
        )
        if projected or await self._has_memory_core_history(tenant.id):
            return await recall_v2(
                self.relation_db, tenant.id, query, limit=min(int(limit), 6),
                spaces=spaces, user=user,
            )
        return recall_pack(await self.payloads(tenant.id), query,
                           today=today, limit=limit)

    async def memory_digest(
        self, user: User, *, companion_id: str | None = "amy"
    ) -> dict:
        from .retrieval import digest_for_user  # noqa: PLC0415

        return await digest_for_user(self.relation_db, user, companion_id=companion_id)

    async def memory_recall_v2(
        self, user: User, query: str, *, limit: int = 4,
        companion_id: str | None = "amy",
    ) -> dict:
        from .retrieval import recall_for_user  # noqa: PLC0415

        return await recall_for_user(
            self.relation_db, user, query, limit=limit, companion_id=companion_id
        )

    async def ensure_tenant(self, name: str, *, mode: str) -> Tenant:
        result = await self.relation_db.execute(
            select(Tenant).where(Tenant.name == name)
        )
        tenant = result.scalar_one_or_none()
        if tenant is None:
            tenant = Tenant(name=name, mode=mode)
            self.relation_db.add(tenant)
        else:
            tenant.mode = mode
        await self.relation_db.commit()
        await self.relation_db.refresh(tenant)
        return tenant


def get_personal_service(
    relation_db: AsyncSession = Depends(get_relation_db),
) -> PersonalService:
    return PersonalService(relation_db=relation_db)
