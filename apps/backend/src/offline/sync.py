"""离线内容 op-log：字段级 LWW 版本、幂等 op_id、冲突隔离与人工处理。"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.models import OfflineDocument, OfflineOperation, PluginAudit, User

DOC_FIELDS = ("title", "body", "tags")
MAX_TAGS = 32
MAX_TAG_CHARS = 40
MAX_TITLE_CHARS = 200
MAX_BODY_CHARS = 200_000
OP_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def normalize_doc_value(field: str, value: Any) -> Any:
    if field == "title":
        if not isinstance(value, str):
            raise ValueError("title 必须是字符串")
        text = value.strip()
        if len(text) > MAX_TITLE_CHARS:
            raise ValueError(f"title 不能超过 {MAX_TITLE_CHARS} 字")
        return text
    if field == "body":
        if not isinstance(value, str):
            raise ValueError("body 必须是字符串")
        if len(value) > MAX_BODY_CHARS:
            raise ValueError(f"body 不能超过 {MAX_BODY_CHARS} 字")
        return value
    if field == "tags":
        if not isinstance(value, list):
            raise ValueError("tags 必须是字符串数组")
        out: list[str] = []
        for item in value:
            if not isinstance(item, str):
                raise ValueError("tags 必须是字符串数组")
            tag = item.strip()
            if not tag:
                continue
            if len(tag) > MAX_TAG_CHARS:
                raise ValueError(f"单个 tag 不能超过 {MAX_TAG_CHARS} 字")
            if tag not in out:
                out.append(tag)
            if len(out) > MAX_TAGS:
                raise ValueError(f"tags 不能超过 {MAX_TAGS} 个")
        return out
    raise ValueError(f"不支持的字段：{field}")


def normalize_doc_fields(raw: dict[str, Any] | None) -> dict[str, Any]:
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ValueError("文档内容必须是对象")
    unknown = [key for key in raw if key not in DOC_FIELDS]
    if unknown:
        raise ValueError(f"不支持的文档字段：{', '.join(unknown)}")
    return {
        "title": normalize_doc_value("title", raw.get("title", "")),
        "body": normalize_doc_value("body", raw.get("body", "")),
        "tags": normalize_doc_value("tags", raw.get("tags", [])),
    }


def serialize_doc(row: OfflineDocument) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "tenant_id": row.tenant_id,
        "owner_user_id": row.owner_user_id,
        "title": row.title,
        "body": row.body,
        "tags": list(row.tags or []),
        "revisions": dict(row.revisions or {}),
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
    }


def serialize_conflict(row: OfflineOperation) -> dict[str, Any]:
    detail = dict(row.conflict or {})
    return {
        "op_id": row.op_id,
        "doc_id": str(row.doc_id),
        "replica_id": row.replica_id,
        "field": row.field,
        "value": row.value,
        "base_op_id": row.base_op_id,
        "reason": row.reason,
        "conflict": detail,
        "received_at": _iso(row.received_at),
        "resolved_at": _iso(row.resolved_at),
        "resolution": row.resolution,
    }


class OfflineSyncService:
    def __init__(self, db: AsyncSession):
        self.db = db

    def _audit(
        self,
        user_id: int,
        tenant_id: int,
        *,
        action: str,
        target: str,
        detail: dict[str, Any],
    ) -> None:
        self.db.add(
            PluginAudit(
                tenant_id=tenant_id,
                user_id=user_id,
                profile="offline",
                action=action,
                target=target[:255],
                status="ok",
                detail=detail,
            )
        )

    async def list_docs(self, tenant_id: int) -> list[dict[str, Any]]:
        rows = (
            await self.db.execute(
                select(OfflineDocument)
                .where(OfflineDocument.tenant_id == int(tenant_id))
                .order_by(OfflineDocument.updated_at.desc(), OfflineDocument.id)
            )
        ).scalars().all()
        return [serialize_doc(row) for row in rows]

    async def get_doc(self, tenant_id: int, doc_id: str) -> dict[str, Any]:
        doc_uuid = _doc_uuid_or_404(doc_id)
        row = (
            await self.db.execute(
                select(OfflineDocument).where(
                    OfflineDocument.id == doc_uuid,
                    OfflineDocument.tenant_id == int(tenant_id),
                )
            )
        ).scalar_one_or_none()
        if row is None:
            raise HTTPException(status_code=404, detail="离线文档不存在")
        return serialize_doc(row)

    async def create_doc(
        self,
        user: User,
        tenant_id: int,
        *,
        title: str = "",
        body: str = "",
        tags: list[str] | None = None,
    ) -> dict[str, Any]:
        try:
            values = normalize_doc_fields(
                {"title": title, "body": body, "tags": tags or []}
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        doc_id = uuid4()
        op_id = str(uuid4())
        row = OfflineDocument(
            id=doc_id,
            tenant_id=int(tenant_id),
            owner_user_id=user.id,
            title=values["title"],
            body=values["body"],
            tags=values["tags"],
            revisions={field: op_id for field in DOC_FIELDS},
        )
        self.db.add(row)
        self.db.add(
            OfflineOperation(
                op_id=op_id,
                tenant_id=int(tenant_id),
                doc_id=doc_id,
                user_id=user.id,
                replica_id="server",
                kind="create",
                value=values,
                status="accepted",
            )
        )
        self._audit(
            user.id,
            int(tenant_id),
            action="doc_create",
            target=str(doc_id),
            detail={"fields": list(DOC_FIELDS)},
        )
        await self.db.commit()
        await self.db.refresh(row)
        return serialize_doc(row)

    async def sync(
        self,
        user: User,
        pack_ctx,
        ops: list[Any],
    ) -> dict[str, Any]:
        tenant_id = int(pack_ctx.tenant_id)
        accepted: list[str] = []
        duplicates: list[str] = []
        conflicts: list[dict[str, Any]] = []
        rejected: list[dict[str, Any]] = []
        touched: list[str] = []
        device_uuid = _optional_uuid(getattr(pack_ctx, "device_id", None))

        for op in ops:
            op_id = str(getattr(op, "op_id", "") or "")
            if not OP_ID_RE.fullmatch(op_id):
                rejected.append({"op_id": op_id, "reason": "invalid_op_id"})
                continue
            existing = (
                await self.db.execute(
                    select(OfflineOperation).where(
                        OfflineOperation.tenant_id == tenant_id,
                        OfflineOperation.op_id == op_id,
                    )
                )
            ).scalar_one_or_none()
            if existing is not None:
                duplicates.append(op_id)
                if existing.status == "conflict" and existing.resolved_at is None:
                    if existing.conflict:
                        conflicts.append(dict(existing.conflict))
                continue

            raw_doc_id = str(getattr(op, "doc_id", "") or "")
            try:
                doc_uuid = UUID(raw_doc_id)
            except (TypeError, ValueError):
                rejected.append({"op_id": op_id, "reason": "invalid_doc_id"})
                continue

            try:
                result = await self._apply_op(
                    user,
                    tenant_id,
                    pack_ctx,
                    op,
                    op_id=op_id,
                    doc_uuid=doc_uuid,
                    device_uuid=device_uuid,
                )
            except ValueError as exc:
                rejected.append({"op_id": op_id, "reason": str(exc)})
                continue
            if result["status"] == "accepted":
                accepted.append(op_id)
            elif result["status"] == "duplicate":
                duplicates.append(op_id)
            elif result["status"] == "conflict":
                if result.get("conflict"):
                    conflicts.append(result["conflict"])
            elif result["status"] == "rejected":
                rejected.append({"op_id": op_id, "reason": result["reason"]})
            if result.get("doc_id"):
                touched.append(str(result["doc_id"]))

        docs: list[dict[str, Any]] = []
        for doc_id in dict.fromkeys(touched):
            row = (
                await self.db.execute(
                    select(OfflineDocument).where(
                        OfflineDocument.id == UUID(doc_id),
                        OfflineDocument.tenant_id == tenant_id,
                    )
                )
            ).scalar_one_or_none()
            if row is not None:
                docs.append(serialize_doc(row))
        counts = {
            "accepted": len(accepted),
            "duplicates": len(duplicates),
            "conflicts": len(conflicts),
            "rejected": len(rejected),
        }
        self._audit(
            user.id,
            tenant_id,
            action="sync",
            target=pack_ctx.row.jti,
            detail={"counts": counts},
        )
        await self.db.commit()
        return {
            "ok": True,
            "pack": {
                "jti": pack_ctx.row.jti,
                "tenant_id": tenant_id,
                "acl_epoch": pack_ctx.acl_epoch,
                "expires_at": pack_ctx.expires_at.isoformat(),
            },
            "counts": counts,
            "accepted": accepted,
            "duplicates": duplicates,
            "conflicts": conflicts,
            "rejected": rejected,
            "docs": docs,
        }

    async def _log(
        self,
        user: User,
        tenant_id: int,
        pack_ctx,
        op,
        *,
        op_id: str,
        doc_uuid: UUID,
        device_uuid: UUID | None,
        kind: str,
        field: str | None,
        value: Any,
        base_op_id: str | None,
        status: str,
        reason: str | None = None,
        conflict: dict[str, Any] | None = None,
    ) -> OfflineOperation:
        row = OfflineOperation(
            op_id=op_id,
            tenant_id=tenant_id,
            doc_id=doc_uuid,
            user_id=user.id,
            device_id=device_uuid,
            pack_jti=pack_ctx.row.jti,
            replica_id=str(getattr(op, "replica_id", "web") or "web")[:64],
            kind=kind,
            field=field,
            value=value,
            base_op_id=base_op_id,
            clock=getattr(op, "clock", None),
            client_at=getattr(op, "client_at", None),
            status=status,
            reason=(reason or "")[:200] or None,
            conflict=conflict,
        )
        self.db.add(row)
        return row

    async def _apply_op(
        self,
        user: User,
        tenant_id: int,
        pack_ctx,
        op,
        *,
        op_id: str,
        doc_uuid: UUID,
        device_uuid: UUID | None,
    ) -> dict[str, Any]:
        kind = str(getattr(op, "kind", "set") or "set")
        base_op_id = getattr(op, "base_op_id", None)
        if kind == "create":
            try:
                values = normalize_doc_fields(getattr(op, "value", None))
            except ValueError as exc:
                await self._log(
                    user, tenant_id, pack_ctx, op, op_id=op_id, doc_uuid=doc_uuid,
                    device_uuid=device_uuid, kind=kind, field=None,
                    value=getattr(op, "value", None), base_op_id=base_op_id,
                    status="rejected", reason=str(exc),
                )
                return {"status": "rejected", "reason": str(exc)}
            found = await self.db.get(OfflineDocument, doc_uuid)
            if found is not None:
                if int(found.tenant_id) != tenant_id:
                    await self._log(
                        user, tenant_id, pack_ctx, op, op_id=op_id, doc_uuid=doc_uuid,
                        device_uuid=device_uuid, kind=kind, field=None, value=values,
                        base_op_id=base_op_id, status="rejected", reason="doc_unavailable",
                    )
                    return {"status": "rejected", "reason": "doc_unavailable"}
                conflict = {
                    "op_id": op_id,
                    "doc_id": str(doc_uuid),
                    "field": None,
                    "current_value": {
                        "title": found.title, "body": found.body,
                        "tags": list(found.tags or []),
                    },
                    "current_op_id": (found.revisions or {}).get("title"),
                    "incoming_value": values,
                    "base_op_id": base_op_id,
                    "reason": "doc_exists",
                }
                await self._log(
                    user, tenant_id, pack_ctx, op, op_id=op_id, doc_uuid=doc_uuid,
                    device_uuid=device_uuid, kind=kind, field=None, value=values,
                    base_op_id=base_op_id, status="conflict",
                    reason="doc_exists", conflict=conflict,
                )
                return {"status": "conflict", "conflict": conflict, "doc_id": doc_uuid}
            row = OfflineDocument(
                id=doc_uuid,
                tenant_id=tenant_id,
                owner_user_id=user.id,
                title=values["title"],
                body=values["body"],
                tags=values["tags"],
                revisions={field: op_id for field in DOC_FIELDS},
            )
            self.db.add(row)
            await self._log(
                user, tenant_id, pack_ctx, op, op_id=op_id, doc_uuid=doc_uuid,
                device_uuid=device_uuid, kind=kind, field=None, value=values,
                base_op_id=base_op_id, status="accepted",
            )
            return {"status": "accepted", "doc_id": doc_uuid}

        if kind != "set":
            await self._log(
                user, tenant_id, pack_ctx, op, op_id=op_id, doc_uuid=doc_uuid,
                device_uuid=device_uuid, kind=kind, field=None,
                value=getattr(op, "value", None), base_op_id=base_op_id,
                status="rejected", reason="unsupported_kind",
            )
            return {"status": "rejected", "reason": "unsupported_kind"}
        field = str(getattr(op, "field", "") or "")
        if field not in DOC_FIELDS:
            await self._log(
                user, tenant_id, pack_ctx, op, op_id=op_id, doc_uuid=doc_uuid,
                device_uuid=device_uuid, kind=kind, field=field or None,
                value=getattr(op, "value", None), base_op_id=base_op_id,
                status="rejected", reason="unsupported_field",
            )
            return {"status": "rejected", "reason": "unsupported_field"}
        raw_value = getattr(op, "value", None)
        try:
            value = normalize_doc_value(field, raw_value)
        except ValueError as exc:
            await self._log(
                user, tenant_id, pack_ctx, op, op_id=op_id, doc_uuid=doc_uuid,
                device_uuid=device_uuid, kind=kind, field=field, value=raw_value,
                base_op_id=base_op_id, status="rejected", reason=str(exc),
            )
            return {"status": "rejected", "reason": str(exc)}
        doc = (
            await self.db.execute(
                select(OfflineDocument).where(
                    OfflineDocument.id == doc_uuid,
                    OfflineDocument.tenant_id == tenant_id,
                )
            )
        ).scalar_one_or_none()
        if doc is None:
            await self._log(
                user, tenant_id, pack_ctx, op, op_id=op_id, doc_uuid=doc_uuid,
                device_uuid=device_uuid, kind=kind, field=field, value=value,
                base_op_id=base_op_id, status="rejected", reason="doc_not_found",
            )
            return {"status": "rejected", "reason": "doc_not_found"}
        revisions = dict(doc.revisions or {})
        current_rev = revisions.get(field)
        current_value = getattr(doc, field)
        if base_op_id != current_rev:
            if current_value == value:
                await self._log(
                    user, tenant_id, pack_ctx, op, op_id=op_id, doc_uuid=doc_uuid,
                    device_uuid=device_uuid, kind=kind, field=field, value=value,
                    base_op_id=base_op_id, status="accepted", reason="already_current",
                )
                return {"status": "accepted", "doc_id": doc_uuid}
            conflict = {
                "op_id": op_id,
                "doc_id": str(doc_uuid),
                "field": field,
                "current_value": current_value,
                "current_op_id": current_rev,
                "incoming_value": value,
                "base_op_id": base_op_id,
                "reason": "base_mismatch",
            }
            await self._log(
                user, tenant_id, pack_ctx, op, op_id=op_id, doc_uuid=doc_uuid,
                device_uuid=device_uuid, kind=kind, field=field, value=value,
                base_op_id=base_op_id, status="conflict",
                reason="base_mismatch", conflict=conflict,
            )
            return {"status": "conflict", "conflict": conflict, "doc_id": doc_uuid}
        setattr(doc, field, value)
        revisions[field] = op_id
        doc.revisions = revisions
        await self._log(
            user, tenant_id, pack_ctx, op, op_id=op_id, doc_uuid=doc_uuid,
            device_uuid=device_uuid, kind=kind, field=field, value=value,
            base_op_id=base_op_id, status="accepted",
        )
        return {"status": "accepted", "doc_id": doc_uuid}

    async def list_conflicts(
        self, tenant_id: int, *, unresolved_only: bool = True, limit: int = 100
    ) -> list[dict[str, Any]]:
        stmt = select(OfflineOperation).where(
            OfflineOperation.tenant_id == int(tenant_id),
            OfflineOperation.status == "conflict",
        )
        if unresolved_only:
            stmt = stmt.where(OfflineOperation.resolved_at.is_(None))
        rows = (
            await self.db.execute(
                stmt.order_by(OfflineOperation.received_at.desc()).limit(min(limit, 200))
            )
        ).scalars().all()
        return [serialize_conflict(row) for row in rows]

    async def resolve_conflict(
        self,
        user: User,
        tenant_id: int,
        op_id: str,
        *,
        action: str,
    ) -> dict[str, Any]:
        if action not in ("keep_current", "apply_offline"):
            raise HTTPException(status_code=422, detail="action 只能是 keep_current 或 apply_offline")
        row = (
            await self.db.execute(
                select(OfflineOperation).where(
                    OfflineOperation.tenant_id == int(tenant_id),
                    OfflineOperation.op_id == op_id,
                    OfflineOperation.status == "conflict",
                )
            )
        ).scalar_one_or_none()
        if row is None:
            raise HTTPException(status_code=404, detail="冲突不存在")
        if row.resolved_at is not None:
            raise HTTPException(status_code=409, detail="冲突已处理")
        doc: OfflineDocument | None = None
        if action == "apply_offline":
            if row.field not in DOC_FIELDS:
                raise HTTPException(status_code=422, detail="冲突操作缺少可应用字段")
            doc = (
                await self.db.execute(
                    select(OfflineDocument).where(
                        OfflineDocument.id == row.doc_id,
                        OfflineDocument.tenant_id == int(tenant_id),
                    )
                )
            ).scalar_one_or_none()
            if doc is None:
                raise HTTPException(status_code=404, detail="目标文档不存在")
            try:
                value = normalize_doc_value(row.field, row.value)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            setattr(doc, row.field, value)
            revisions = dict(doc.revisions or {})
            revisions[row.field] = row.op_id
            doc.revisions = revisions
        row.resolved_at = _now()
        row.resolution = action
        self._audit(
            user.id,
            int(tenant_id),
            action="conflict_resolve",
            target=op_id,
            detail={"resolution": action},
        )
        await self.db.commit()
        if doc is not None:
            await self.db.refresh(doc)
        return {
            "resolution": action,
            "resolved_op_id": row.op_id,
            "conflict": serialize_conflict(row),
            "doc": serialize_doc(doc) if doc is not None else None,
        }


def _doc_uuid_or_404(value: str) -> UUID:
    try:
        return UUID(str(value))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=404, detail="离线文档不存在") from exc


def _optional_uuid(value: Any) -> UUID | None:
    if value is None:
        return None
    try:
        return UUID(str(value))
    except (TypeError, ValueError):
        return None
