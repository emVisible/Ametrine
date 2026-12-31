"""E2EE 记忆保险库（路线 A：服务端盲存）：设备公钥/密钥包裹/密文条目与同步。

服务端只保存设备公钥 JWK、客户端包裹的密钥密文与 AES-GCM 密文/墓碑，不解析、不记录
任何明文记忆；解密只发生在客户端。Amy 需要这些记忆时由客户端在本轮请求里临时提供
解密后的文本（`e2ee_memory`），服务端仅注入当前 prompt，不落消息表/meta/记忆表。
"""

from __future__ import annotations

import base64
import re
from datetime import datetime, timezone
from typing import Any, Literal
from uuid import UUID, uuid4

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete as sa_delete
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from src.llm.prompt import wrap_memory_evidence
from src.models import (
    E2eeDeviceKey,
    E2eeKeyWrap,
    E2eeMemoryItem,
    PersonalMemoryItem,
    PluginAudit,
    User,
)

from .service import PersonalService

ITEM_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")
B64URL_RE = re.compile(r"^[A-Za-z0-9_-]+={0,2}$")
CURSOR_RE = re.compile(r"^v1:(\d+)$")
DEVICE_ALGORITHMS = ("ECDH-P256",)
WRAP_ALGORITHMS = ("ECDH-P256+HKDF-SHA256+A256GCM",)
ITEM_ALGORITHMS = ("AES-256-GCM",)
MAX_ACTIVE_DEVICES = 10
MAX_WRAPPED_KEY_CHARS = 16384
MAX_CIPHERTEXT_CHARS = 32768
MAX_NONCE_CHARS = 128
MAX_ITEM_ID_CHARS = 64
_JWK_ALLOWED_KEYS = {"kty", "crv", "x", "y", "ext", "key_ops", "use"}


class _ForbidExtra(BaseModel):
    model_config = ConfigDict(extra="forbid")


class E2eeDeviceRegisterIn(_ForbidExtra):
    label: str = Field("", max_length=120)
    algorithm: Literal["ECDH-P256"] = "ECDH-P256"
    public_key_jwk: dict[str, Any]


class E2eeKeyWrapIn(_ForbidExtra):
    key_version: int = Field(1, ge=1, le=1_000_000)
    algorithm: Literal["ECDH-P256+HKDF-SHA256+A256GCM"] = (
        "ECDH-P256+HKDF-SHA256+A256GCM"
    )
    wrapped_key: str = Field(..., min_length=32, max_length=MAX_WRAPPED_KEY_CHARS)


class E2eeMemoryItemIn(_ForbidExtra):
    key_version: int = Field(1, ge=1, le=1_000_000)
    alg: Literal["AES-256-GCM"] = "AES-256-GCM"
    nonce: str = Field("", max_length=MAX_NONCE_CHARS)
    ciphertext: str = Field("", max_length=MAX_CIPHERTEXT_CHARS)
    deleted: bool = False


class E2eeMemoryMigrateIn(_ForbidExtra):
    source_memory_id: str = Field(..., min_length=1, max_length=64)
    vault_item_id: str = Field(..., min_length=1, max_length=64)
    confirm: bool = False


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _is_b64url(value: str, *, min_len: int = 1, max_len: int = 4096) -> bool:
    text_value = str(value or "")
    if not text_value or len(text_value) > max_len:
        return False
    if not B64URL_RE.fullmatch(text_value):
        return False
    try:
        base64.urlsafe_b64decode(text_value + "=" * (-len(text_value) % 4))
    except Exception:  # noqa: BLE001
        return False
    return True


def validate_public_key_jwk(jwk: Any) -> dict[str, Any]:
    if not isinstance(jwk, dict):
        raise HTTPException(status_code=422, detail="public_key_jwk 必须是对象")
    if "d" in jwk:
        raise HTTPException(status_code=422, detail="只接受公钥 JWK，不允许包含私钥 d")
    if set(jwk) - _JWK_ALLOWED_KEYS:
        raise HTTPException(status_code=422, detail="public_key_jwk 含未知字段")
    if jwk.get("kty") != "EC" or jwk.get("crv") != "P-256":
        raise HTTPException(status_code=422, detail="仅支持 EC P-256 设备公钥")
    for coord in ("x", "y"):
        if not _is_b64url(str(jwk.get(coord) or ""), min_len=40, max_len=64):
            raise HTTPException(status_code=422, detail=f"public_key_jwk.{coord} 不合法")
        raw = base64.urlsafe_b64decode(
            str(jwk[coord]) + "=" * (-len(str(jwk[coord])) % 4)
        )
        if len(raw) != 32:
            raise HTTPException(status_code=422, detail=f"public_key_jwk.{coord} 长度不合法")
    if "key_ops" in jwk and not isinstance(jwk.get("key_ops"), list):
        raise HTTPException(status_code=422, detail="public_key_jwk.key_ops 不合法")
    if len(str(jwk)) > 2048:
        raise HTTPException(status_code=422, detail="public_key_jwk 过大")
    return {key: jwk[key] for key in jwk}


def ephemeral_e2ee_context(items: Any) -> str:
    """把客户端本轮临时解密的 E2EE 记忆包成低权威数据块；空输入返回空串。"""
    if not items:
        return ""
    lines: list[str] = []
    total = 0
    entries = list(items)[:12]
    for item in entries:
        if hasattr(item, "model_dump"):
            item = item.model_dump()
        if not isinstance(item, dict):
            continue
        cid = " ".join(str(item.get("id") or "").split())[:64]
        body = " ".join(str(item.get("text") or "").split())[:2000]
        if not cid or not body:
            continue
        total += len(body)
        if total > 6000:
            break
        lines.append(f"[e2ee:{cid}] {body}")
    if not lines:
        return ""
    return wrap_memory_evidence(
        "以下是用户客户端在本轮临时解密的 E2EE 记忆（仅本轮可用，不落盘）：\n"
        + "\n".join(lines)
    )


class E2eeService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def _tenant_id(self, user: User) -> int:
        return await PersonalService(self.db).tenant_id(user)

    def _audit(
        self,
        user: User,
        *,
        tenant_id: int,
        action: str,
        target: str,
        detail: dict[str, Any] | None = None,
    ) -> None:
        self.db.add(
            PluginAudit(
                tenant_id=int(tenant_id),
                user_id=user.id,
                profile="personal-e2ee",
                action=action,
                target=str(target)[:255],
                status="ok",
                detail=detail or {},
            )
        )

    @staticmethod
    def _serialize_wrap(row: E2eeKeyWrap) -> dict[str, Any]:
        return {
            "key_version": int(row.key_version),
            "algorithm": row.algorithm,
            "wrapped_key": row.wrapped_key,
            "created_at": _iso(row.created_at),
        }

    @classmethod
    def _serialize_device(
        cls, row: E2eeDeviceKey, wraps: list[E2eeKeyWrap] | None = None
    ) -> dict[str, Any]:
        return {
            "id": str(row.id),
            "label": row.label or "",
            "algorithm": row.algorithm,
            "public_key_jwk": row.public_key_jwk or {},
            "status": row.status,
            "wrapped_keys": [cls._serialize_wrap(w) for w in (wraps or [])],
            "created_at": _iso(row.created_at),
            "updated_at": _iso(row.updated_at),
            "revoked_at": _iso(row.revoked_at),
        }

    @staticmethod
    def _serialize_item(row: E2eeMemoryItem) -> dict[str, Any]:
        return {
            "item_id": row.item_id,
            "seq": int(row.seq),
            "key_version": int(row.key_version),
            "alg": row.alg,
            "nonce": row.nonce or "",
            "ciphertext": row.ciphertext or "",
            "deleted": bool(row.deleted),
            "updated_at": _iso(row.updated_at),
        }

    async def _owned_device(
        self, tenant_id: int, user_id: int, device_id: str
    ) -> E2eeDeviceKey:
        try:
            did = UUID(str(device_id))
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=404, detail="E2EE 设备不存在") from exc
        row = await self.db.scalar(
            select(E2eeDeviceKey).where(
                E2eeDeviceKey.id == did,
                E2eeDeviceKey.tenant_id == int(tenant_id),
                E2eeDeviceKey.user_id == user_id,
            )
        )
        if row is None:
            raise HTTPException(status_code=404, detail="E2EE 设备不存在")
        return row

    async def register_device(
        self, user: User, body: E2eeDeviceRegisterIn
    ) -> dict[str, Any]:
        tenant_id = await self._tenant_id(user)
        algorithm = str(body.algorithm or "").strip()
        if algorithm not in DEVICE_ALGORITHMS:
            raise HTTPException(status_code=422, detail="不支持的设备密钥算法")
        jwk = validate_public_key_jwk(body.public_key_jwk)
        active = int(
            await self.db.scalar(
                select(func.count())
                .select_from(E2eeDeviceKey)
                .where(
                    E2eeDeviceKey.tenant_id == int(tenant_id),
                    E2eeDeviceKey.user_id == user.id,
                    E2eeDeviceKey.status == "active",
                )
            )
            or 0
        )
        if active >= MAX_ACTIVE_DEVICES:
            raise HTTPException(
                status_code=409,
                detail=f"活跃 E2EE 设备已达上限（{MAX_ACTIVE_DEVICES}），请先撤销旧设备",
            )
        row = E2eeDeviceKey(
            tenant_id=int(tenant_id),
            user_id=user.id,
            label=" ".join(str(body.label or "").split())[:120],
            algorithm=algorithm,
            public_key_jwk=jwk,
            status="active",
        )
        self.db.add(row)
        await self.db.flush()
        self._audit(
            user,
            tenant_id=int(tenant_id),
            action="e2ee_device_register",
            target=str(row.id),
            detail={"algorithm": algorithm},
        )
        await self.db.commit()
        await self.db.refresh(row)
        return self._serialize_device(row, [])

    async def list_devices(self, user: User) -> dict[str, Any]:
        tenant_id = await self._tenant_id(user)
        devices = (
            await self.db.execute(
                select(E2eeDeviceKey)
                .where(
                    E2eeDeviceKey.tenant_id == int(tenant_id),
                    E2eeDeviceKey.user_id == user.id,
                )
                .order_by(E2eeDeviceKey.created_at.asc(), E2eeDeviceKey.id.asc())
            )
        ).scalars().all()
        ids = [row.id for row in devices]
        wraps_by_device: dict[Any, list[E2eeKeyWrap]] = {did: [] for did in ids}
        if ids:
            wraps = (
                await self.db.execute(
                    select(E2eeKeyWrap)
                    .where(E2eeKeyWrap.device_key_id.in_(ids))
                    .order_by(
                        E2eeKeyWrap.key_version.desc(),
                        E2eeKeyWrap.created_at.desc(),
                    )
                )
            ).scalars().all()
            for item in wraps:
                wraps_by_device.setdefault(item.device_key_id, []).append(item)
        items = [
            self._serialize_device(row, wraps_by_device.get(row.id, []))
            for row in devices
        ]
        return {"items": items, "total": len(items)}

    async def revoke_device(self, user: User, device_id: str) -> dict[str, Any]:
        tenant_id = await self._tenant_id(user)
        row = await self._owned_device(int(tenant_id), user.id, device_id)
        if row.status != "revoked":
            deleted = await self.db.execute(
                sa_delete(E2eeKeyWrap).where(E2eeKeyWrap.device_key_id == row.id)
            )
            row.status = "revoked"
            row.revoked_at = _now()
            row.updated_at = _now()
            self._audit(
                user,
                tenant_id=int(tenant_id),
                action="e2ee_device_revoke",
                target=str(row.id),
                detail={
                    "status": "revoked",
                    "wraps_deleted": int(deleted.rowcount or 0),
                },
            )
            await self.db.commit()
            await self.db.refresh(row)
        return self._serialize_device(row, [])

    async def put_key_wrap(
        self, user: User, device_id: str, body: E2eeKeyWrapIn
    ) -> dict[str, Any]:
        tenant_id = await self._tenant_id(user)
        device = await self._owned_device(int(tenant_id), user.id, device_id)
        if device.status != "active":
            raise HTTPException(status_code=409, detail="设备已撤销，不能写入密钥包裹")
        if body.algorithm not in WRAP_ALGORITHMS:
            raise HTTPException(status_code=422, detail="不支持的密钥包裹算法")
        if not _is_b64url(body.wrapped_key, min_len=32, max_len=MAX_WRAPPED_KEY_CHARS):
            raise HTTPException(status_code=422, detail="wrapped_key 必须是 base64url 不透明包裹")
        existing = await self.db.scalar(
            select(E2eeKeyWrap).where(
                E2eeKeyWrap.device_key_id == device.id,
                E2eeKeyWrap.key_version == int(body.key_version),
            )
        )
        if existing is not None:
            existing.algorithm = body.algorithm
            existing.wrapped_key = body.wrapped_key
            existing.created_at = _now()
            row = existing
        else:
            row = E2eeKeyWrap(
                tenant_id=int(tenant_id),
                user_id=user.id,
                device_key_id=device.id,
                key_version=int(body.key_version),
                algorithm=body.algorithm,
                wrapped_key=body.wrapped_key,
            )
            self.db.add(row)
        await self.db.flush()
        self._audit(
            user,
            tenant_id=int(tenant_id),
            action="e2ee_key_wrap_put",
            target=str(device.id),
            detail={"key_version": int(body.key_version), "algorithm": body.algorithm},
        )
        await self.db.commit()
        await self.db.refresh(row)
        return {
            "device_id": str(device.id),
            **self._serialize_wrap(row),
        }

    async def delete_key_wrap(
        self, user: User, device_id: str, key_version: int
    ) -> dict[str, Any]:
        tenant_id = await self._tenant_id(user)
        device = await self._owned_device(int(tenant_id), user.id, device_id)
        if key_version < 1 or key_version > 1_000_000:
            raise HTTPException(status_code=422, detail="key_version 不合法")
        existing = await self.db.scalar(
            select(E2eeKeyWrap).where(
                E2eeKeyWrap.device_key_id == device.id,
                E2eeKeyWrap.key_version == int(key_version),
            )
        )
        if existing is not None:
            await self.db.delete(existing)
            self._audit(
                user,
                tenant_id=int(tenant_id),
                action="e2ee_key_wrap_delete",
                target=str(device.id),
                detail={"key_version": int(key_version)},
            )
            await self.db.commit()
        return {
            "ok": True,
            "device_id": str(device.id),
            "key_version": int(key_version),
        }

    async def _next_seq(self) -> int:
        value = await self.db.scalar(text("SELECT nextval('e2ee_memory_item_seq')"))
        return int(value)

    async def put_memory_item(
        self, user: User, item_id: str, body: E2eeMemoryItemIn
    ) -> dict[str, Any]:
        tenant_id = await self._tenant_id(user)
        clean_id = str(item_id or "").strip()
        if not ITEM_ID_RE.fullmatch(clean_id) or len(clean_id) > MAX_ITEM_ID_CHARS:
            raise HTTPException(status_code=422, detail="item_id 不合法")
        if body.alg not in ITEM_ALGORITHMS:
            raise HTTPException(status_code=422, detail="不支持的密文算法")
        if body.deleted:
            nonce, ciphertext = "", ""
        else:
            if not _is_b64url(body.nonce, min_len=8, max_len=MAX_NONCE_CHARS):
                raise HTTPException(status_code=422, detail="nonce 不合法")
            if not _is_b64url(
                body.ciphertext, min_len=16, max_len=MAX_CIPHERTEXT_CHARS
            ):
                raise HTTPException(
                    status_code=422, detail="ciphertext 不合法或超过大小上限"
                )
            nonce, ciphertext = body.nonce, body.ciphertext
        existing = await self.db.scalar(
            select(E2eeMemoryItem).where(
                E2eeMemoryItem.tenant_id == int(tenant_id),
                E2eeMemoryItem.item_id == clean_id,
            )
        )
        now = _now()
        if existing is not None:
            if existing.user_id != user.id:
                raise HTTPException(status_code=404, detail="E2EE 记忆条目不存在")
            row = existing
            row.key_version = int(body.key_version)
            row.alg = body.alg
            row.nonce = nonce
            row.ciphertext = ciphertext
            row.deleted = bool(body.deleted)
            row.seq = await self._next_seq()
            row.updated_at = now
        else:
            row = E2eeMemoryItem(
                tenant_id=int(tenant_id),
                user_id=user.id,
                item_id=clean_id,
                seq=await self._next_seq(),
                key_version=int(body.key_version),
                alg=body.alg,
                nonce=nonce,
                ciphertext=ciphertext,
                deleted=bool(body.deleted),
            )
            self.db.add(row)
        await self.db.flush()
        self._audit(
            user,
            tenant_id=int(tenant_id),
            action="e2ee_memory_put",
            target=clean_id,
            detail={
                "key_version": int(body.key_version),
                "deleted": bool(body.deleted),
                "ciphertext_chars": len(ciphertext),
            },
        )
        await self.db.commit()
        await self.db.refresh(row)
        return self._serialize_item(row)

    async def delete_memory_item(self, user: User, item_id: str) -> dict[str, Any]:
        tenant_id = await self._tenant_id(user)
        clean_id = str(item_id or "").strip()
        if not ITEM_ID_RE.fullmatch(clean_id):
            raise HTTPException(status_code=404, detail="E2EE 记忆条目不存在")
        row = await self.db.scalar(
            select(E2eeMemoryItem).where(
                E2eeMemoryItem.tenant_id == int(tenant_id),
                E2eeMemoryItem.user_id == user.id,
                E2eeMemoryItem.item_id == clean_id,
            )
        )
        if row is None:
            raise HTTPException(status_code=404, detail="E2EE 记忆条目不存在")
        if not row.deleted:
            row.deleted = True
            row.nonce = ""
            row.ciphertext = ""
            row.seq = await self._next_seq()
            row.updated_at = _now()
            self._audit(
                user,
                tenant_id=int(tenant_id),
                action="e2ee_memory_put",
                target=clean_id,
                detail={"deleted": True, "ciphertext_chars": 0},
            )
            await self.db.commit()
            await self.db.refresh(row)
        return self._serialize_item(row)

    async def migrate_plaintext_memory(
        self, user: User, body: E2eeMemoryMigrateIn
    ) -> dict[str, Any]:
        """客户端已把明文记忆加密写入保险库后，擦除服务端明文/账本副本（不可恢复）。"""
        tenant_id = await self._tenant_id(user)
        if body.confirm is not True:
            raise HTTPException(status_code=422, detail="迁移需要 confirm=true")
        source_id = str(body.source_memory_id or "").strip()
        vault_item_id = str(body.vault_item_id or "").strip()
        if not ITEM_ID_RE.fullmatch(vault_item_id):
            raise HTTPException(status_code=422, detail="vault_item_id 不合法")
        source = await self.db.scalar(
            select(PersonalMemoryItem).where(
                PersonalMemoryItem.id == source_id,
                PersonalMemoryItem.tenant_id == int(tenant_id),
            )
        )
        if source is None:
            raise HTTPException(status_code=404, detail="明文记忆不存在")
        vault = await self.db.scalar(
            select(E2eeMemoryItem).where(
                E2eeMemoryItem.tenant_id == int(tenant_id),
                E2eeMemoryItem.user_id == user.id,
                E2eeMemoryItem.item_id == vault_item_id,
            )
        )
        if vault is None or vault.deleted or not (vault.ciphertext or "").strip():
            raise HTTPException(
                status_code=409, detail="请先把该记忆加密写入保险库（有效密文条目）再迁移"
            )
        from .erase import erase_memory_item  # noqa: PLC0415

        result = await erase_memory_item(
            self.db,
            user=user,
            tenant_id=int(tenant_id),
            item_id=source_id,
            confirm=True,
            reason="e2ee-migrate",
            allow_non_retracted=True,
            skip_backup=True,
            extra_provenance={"vault_item_id": vault_item_id},
        )
        self._audit(
            user,
            tenant_id=int(tenant_id),
            action="e2ee_memory_migrate",
            target=source_id,
            detail={
                "vault_item_id": vault_item_id,
                "erased_traces": int(result.get("erased_traces") or 0),
                "chain_rewritten_from": result.get("chain_rewritten_from"),
            },
        )
        await self.db.commit()
        return {
            "ok": True,
            "source_memory_id": source_id,
            "vault_item_id": vault_item_id,
            "backup_name": result.get("backup", {}).get("name"),
            "erased_traces": result.get("erased_traces", 0),
            "scrubbed_tasks": result.get("scrubbed_tasks", 0),
            "scrubbed_inputs": result.get("scrubbed_inputs", 0),
            "chain_rewritten_from": result.get("chain_rewritten_from"),
        }

    async def sync(
        self,
        user: User,
        *,
        cursor: str | None = None,
        limit: int = 200,
    ) -> dict[str, Any]:
        tenant_id = await self._tenant_id(user)
        raw_cursor = str(cursor or "").strip()
        if raw_cursor:
            match = CURSOR_RE.fullmatch(raw_cursor)
            if not match:
                raise HTTPException(status_code=422, detail="游标不合法")
            since = int(match.group(1))
        else:
            since = 0
        bounded = max(1, min(int(limit), 500))
        rows = (
            await self.db.execute(
                select(E2eeMemoryItem)
                .where(
                    E2eeMemoryItem.tenant_id == int(tenant_id),
                    E2eeMemoryItem.user_id == user.id,
                    E2eeMemoryItem.seq > since,
                )
                .order_by(E2eeMemoryItem.seq.asc())
                .limit(bounded + 1)
            )
        ).scalars().all()
        has_more = len(rows) > bounded
        page = rows[:bounded]
        head_seq = int(
            await self.db.scalar(
                select(func.coalesce(func.max(E2eeMemoryItem.seq), 0)).where(
                    E2eeMemoryItem.tenant_id == int(tenant_id),
                    E2eeMemoryItem.user_id == user.id,
                )
            )
            or 0
        )
        next_seq = int(page[-1].seq) if page else since
        return {
            "cursor": f"v1:{next_seq}",
            "full": not raw_cursor,
            "has_more": has_more,
            "head_seq": head_seq,
            "items": [self._serialize_item(row) for row in page],
            "server_time": _iso(_now()),
        }
