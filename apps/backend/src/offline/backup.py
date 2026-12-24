"""租户根密钥/空间派生密钥与 AES-256-GCM 加密离线备份。"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.config import doc_addr
from src.models import OfflineDocument, PluginAudit, TenantKey, User
from src.offline import crypto

KEY_SPACES = ("personal",)
BACKUP_PREFIX = "offline-backup"
BACKUP_NAME_RE = re.compile(
    r"^offline-backup-t(?P<tenant>\d+)-v(?P<version>\d+)-(?P<nonce>[0-9a-f]{8})\.json$"
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _backup_dir() -> Path:
    path = Path(doc_addr) / "offline_backups"
    path.mkdir(parents=True, exist_ok=True)
    return path


class TenantKeyService:
    def __init__(self, db: AsyncSession):
        self.db = db

    def _audit(
        self,
        user_id: int | None,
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
                profile="offline_key",
                action=action,
                target=target[:255],
                status="ok",
                detail=detail,
            )
        )

    @staticmethod
    def _serialize(row: TenantKey) -> dict[str, Any]:
        return {
            "version": int(row.version),
            "status": row.status,
            "created_at": _iso(row.created_at),
            "retired_at": _iso(row.retired_at),
        }

    async def get_info(self, tenant_id: int) -> dict[str, Any]:
        rows = list(
            (
                await self.db.execute(
                    select(TenantKey)
                    .where(TenantKey.tenant_id == int(tenant_id))
                    .order_by(TenantKey.version.desc())
                )
            ).scalars().all()
        )
        active = next((row for row in rows if row.status == "active"), None)
        return {
            "tenant_id": int(tenant_id),
            "initialized": active is not None,
            "active_version": int(active.version) if active is not None else None,
            "spaces": list(KEY_SPACES),
            "versions": [self._serialize(row) for row in rows],
            "note": "空间密钥由租户根密钥经 HKDF-SHA256 派生，不单独落库；旧版本保留用于解密历史备份。",
        }

    async def ensure_active(
        self, tenant_id: int, *, created_by: int | None = None
    ) -> tuple[TenantKey, bool]:
        rows = list(
            (
                await self.db.execute(
                    select(TenantKey)
                    .where(TenantKey.tenant_id == int(tenant_id))
                    .order_by(TenantKey.version.desc())
                )
            ).scalars().all()
        )
        active = next((row for row in rows if row.status == "active"), None)
        if active is not None:
            return active, False
        version = (int(rows[0].version) + 1) if rows else 1
        raw = crypto.generate_tenant_key()
        row = TenantKey(
            tenant_id=int(tenant_id),
            version=version,
            wrapped_key=crypto.wrap_tenant_key(int(tenant_id), version, raw),
            status="active",
            created_by=created_by,
        )
        self.db.add(row)
        await self.db.flush()
        self._audit(
            created_by,
            int(tenant_id),
            action="init",
            target=f"tenant:{int(tenant_id)}:v{version}",
            detail={"version": version, "spaces": list(KEY_SPACES)},
        )
        return row, True

    async def rotate(self, user: User, tenant_id: int) -> dict[str, Any]:
        rows = list(
            (
                await self.db.execute(
                    select(TenantKey)
                    .where(TenantKey.tenant_id == int(tenant_id))
                    .order_by(TenantKey.version.desc())
                )
            ).scalars().all()
        )
        max_version = max((int(row.version) for row in rows), default=0)
        now = _now()
        for row in rows:
            if row.status == "active":
                row.status = "retired"
                row.retired_at = now
        version = max_version + 1
        raw = crypto.generate_tenant_key()
        created = TenantKey(
            tenant_id=int(tenant_id),
            version=version,
            wrapped_key=crypto.wrap_tenant_key(int(tenant_id), version, raw),
            status="active",
            created_by=user.id,
        )
        self.db.add(created)
        self._audit(
            user.id,
            int(tenant_id),
            action="rotate",
            target=f"tenant:{int(tenant_id)}:v{version}",
            detail={"previous_version": max_version or None, "version": version},
        )
        await self.db.commit()
        info = await self.get_info(tenant_id)
        info["rotated_to"] = version
        info["note"] = (
            "已轮换租户根密钥；旧版本仍保留用于解密已有备份，新备份使用新版本。"
        )
        return info

    async def unwrap(self, row: TenantKey) -> bytes:
        return crypto.unwrap_tenant_key(
            int(row.tenant_id), int(row.version), row.wrapped_key
        )

    async def key_for_version(self, tenant_id: int, version: int) -> TenantKey:
        row = await self.db.get(TenantKey, (int(tenant_id), int(version)))
        if row is None:
            raise HTTPException(
                status_code=404,
                detail=f"租户密钥版本不存在：tenant={tenant_id} v{version}",
            )
        return row


class BackupService:
    def __init__(self, db: AsyncSession):
        self.db = db

    def _audit(
        self,
        user: User,
        tenant_id: int,
        *,
        action: str,
        target: str,
        detail: dict[str, Any],
    ) -> None:
        self.db.add(
            PluginAudit(
                tenant_id=tenant_id,
                user_id=user.id,
                profile="offline_backup",
                action=action,
                target=target[:255],
                status="ok",
                detail=detail,
            )
        )

    @staticmethod
    def _parse_name(tenant_id: int, name: str) -> dict[str, Any] | None:
        match = BACKUP_NAME_RE.fullmatch(str(name or ""))
        if match is None or int(match.group("tenant")) != int(tenant_id):
            return None
        return {
            "tenant_id": int(match.group("tenant")),
            "key_version": int(match.group("version")),
        }

    async def create(self, user: User, tenant_id: int) -> dict[str, Any]:
        from src.offline.sync import OfflineSyncService  # noqa: PLC0415
        from src.personal.service import PersonalService  # noqa: PLC0415

        personal = PersonalService(self.db)
        ledger = await personal.payloads(int(tenant_id))
        house = await personal.house(int(tenant_id))
        docs = await OfflineSyncService(self.db).list_docs(int(tenant_id))

        keys = TenantKeyService(self.db)
        key_row, created_key = await keys.ensure_active(
            int(tenant_id), created_by=user.id
        )
        raw_key = await keys.unwrap(key_row)
        now = _now()
        payload = {
            "v": 1,
            "kind": "ametrine_offline_backup_payload",
            "tenant_id": int(tenant_id),
            "space": "personal",
            "key_version": int(key_row.version),
            "exported_at": now.isoformat(),
            "ledger": ledger,
            "house": house,
            "docs": docs,
            "counts": {
                "ledger_rows": len(ledger),
                "docs": len(docs),
                "has_house": house is not None,
            },
        }
        envelope = crypto.encrypt_backup_payload(
            raw_key,
            tenant_id=int(tenant_id),
            version=int(key_row.version),
            space="personal",
            payload=payload,
            created_at=now.isoformat(),
        )
        name = (
            f"{BACKUP_PREFIX}-t{int(tenant_id)}-v{int(key_row.version)}-"
            f"{uuid4().hex[:8]}.json"
        )
        path = _backup_dir() / name
        tmp_path = path.with_suffix(".json.tmp")
        tmp_path.write_text(
            json.dumps(envelope, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.replace(tmp_path, path)
        file_bytes = path.stat().st_size
        try:
            self._audit(
                user,
                int(tenant_id),
                action="create",
                target=name,
                detail={
                    "key_version": int(key_row.version),
                    "key_created": created_key,
                    "bytes": file_bytes,
                    **payload["counts"],
                },
            )
            await self.db.commit()
        except Exception:
            await self.db.rollback()
            try:
                path.unlink()
            except OSError:
                pass
            raise
        return {
            "name": name,
            "bytes": file_bytes,
            "tenant_id": int(tenant_id),
            "space": "personal",
            "key_version": int(key_row.version),
            "cipher": envelope["cipher"],
            "created_at": now.isoformat(),
            "ciphertext_sha256": envelope["ciphertext_sha256"],
            "counts": payload["counts"],
        }

    async def list_backups(self, tenant_id: int) -> list[dict[str, Any]]:
        prefix = f"{BACKUP_PREFIX}-t{int(tenant_id)}-"
        out: list[dict[str, Any]] = []
        for path in _backup_dir().glob(f"{prefix}*.json"):
            parsed = self._parse_name(tenant_id, path.name)
            if parsed is None or not path.is_file():
                continue
            item: dict[str, Any] = {
                "name": path.name,
                "bytes": path.stat().st_size,
                "tenant_id": int(tenant_id),
                "key_version": parsed["key_version"],
            }
            try:
                envelope = json.loads(path.read_text(encoding="utf-8"))
                item.update(
                    {
                        "created_at": envelope.get("created_at"),
                        "cipher": envelope.get("cipher"),
                        "space": envelope.get("space"),
                        "ciphertext_sha256": envelope.get("ciphertext_sha256"),
                    }
                )
            except Exception:  # noqa: BLE001
                item["error"] = "unreadable"
            out.append(item)
        out.sort(key=lambda item: (str(item.get("created_at") or ""), item["name"]), reverse=True)
        return out

    def path_for(self, tenant_id: int, name: str) -> Path | None:
        if self._parse_name(tenant_id, name) is None:
            return None
        path = _backup_dir() / name
        return path if path.is_file() else None

    async def decrypt_envelope(self, envelope: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(envelope, dict):
            raise HTTPException(status_code=400, detail="备份文件不是对象")
        tenant_id = int(envelope.get("tenant_id") or 0)
        version = int(envelope.get("key_version") or 0)
        if tenant_id <= 0 or version <= 0:
            raise HTTPException(status_code=400, detail="备份头缺少租户或密钥版本")
        keys = TenantKeyService(self.db)
        key_row = await keys.key_for_version(tenant_id, version)
        raw_key = await keys.unwrap(key_row)
        try:
            return crypto.decrypt_backup_payload(raw_key, envelope)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    async def decrypt(self, tenant_id: int, name: str) -> dict[str, Any]:
        path = self.path_for(tenant_id, name)
        if path is None:
            raise HTTPException(status_code=404, detail="加密备份不存在")
        envelope = json.loads(path.read_text(encoding="utf-8"))
        if int(envelope.get("tenant_id") or 0) != int(tenant_id):
            raise HTTPException(status_code=400, detail="备份租户不匹配")
        return await self.decrypt_envelope(envelope)

    async def restore_into_empty_tenant(
        self,
        payload: dict[str, Any],
        *,
        target_tenant_id: int,
        owner_user_id: int,
    ) -> dict[str, Any]:
        """CLI 恢复用：只允许写入空账本租户，保留账本链校验与文档字段版本。"""
        from src.offline.sync import DOC_FIELDS, normalize_doc_fields  # noqa: PLC0415
        from src.personal.replay import collect  # noqa: PLC0415
        from src.personal.service import PersonalService  # noqa: PLC0415

        personal = PersonalService(self.db)
        existing_rows = await personal.payloads(int(target_tenant_id))
        if existing_rows:
            raise ValueError(
                f"目标租户已有 {len(existing_rows)} 条账本记录；只能恢复到空租户"
            )
        ledger = list(payload.get("ledger") or [])
        verdict = collect(ledger)
        if ledger and verdict.get("verdict") != "replay_ok":
            raise ValueError("备份账本链校验失败：" + "; ".join(verdict.get("errors") or []))
        docs = list(payload.get("docs") or [])
        prepared_docs: list[dict[str, Any]] = []
        for raw in docs:
            if not isinstance(raw, dict) or not raw.get("id"):
                raise ValueError("备份文档缺少 id")
            doc_uuid = UUID(str(raw["id"]))
            existing_doc = await self.db.get(OfflineDocument, doc_uuid)
            if existing_doc is not None:
                if int(existing_doc.tenant_id) == int(target_tenant_id):
                    raise ValueError(f"文档 id 已存在：{doc_uuid}")
                # 跨租户恢复到另一空租户时重映射文档 id，避免全局主键冲突
                doc_uuid = uuid4()
            values = normalize_doc_fields(
                {
                    "title": raw.get("title", ""),
                    "body": raw.get("body", ""),
                    "tags": raw.get("tags", []),
                }
            )
            revisions = raw.get("revisions")
            if not isinstance(revisions, dict):
                revisions = {field: str(doc_uuid) for field in DOC_FIELDS}
            prepared_docs.append(
                {
                    "id": doc_uuid,
                    "values": values,
                    "revisions": {str(k): str(v) for k, v in revisions.items()},
                    "created_at": raw.get("created_at"),
                    "updated_at": raw.get("updated_at"),
                }
            )
        if ledger:
            await personal.append_payloads(int(target_tenant_id), ledger)
        house = payload.get("house")
        if house is not None:
            from src.models import PersonalHouse  # noqa: PLC0415
            from sqlalchemy import select  # noqa: PLC0415

            row = (
                await self.db.execute(
                    select(PersonalHouse).where(
                        PersonalHouse.tenant_id == int(target_tenant_id)
                    )
                )
            ).scalar_one_or_none()
            if row is None:
                self.db.add(
                    PersonalHouse(
                        tenant_id=int(target_tenant_id),
                        data=house,
                        source="offline-backup-restore",
                    )
                )
            else:
                row.data = house
        for item in prepared_docs:
            self.db.add(
                OfflineDocument(
                    id=item["id"],
                    tenant_id=int(target_tenant_id),
                    owner_user_id=int(owner_user_id),
                    title=item["values"]["title"],
                    body=item["values"]["body"],
                    tags=item["values"]["tags"],
                    revisions=item["revisions"],
                )
            )
        await self.db.commit()
        verify = await personal.verify(int(target_tenant_id))
        memory_items = 0
        if ledger:
            from src.personal.projection import MemoryProjection  # noqa: PLC0415

            rebuilt = await MemoryProjection(self.db).rebuild(int(target_tenant_id))
            memory_items = int(rebuilt.get("items") or 0)
        return {
            "tenant_id": int(target_tenant_id),
            "ledger_rows": len(ledger),
            "docs": len(prepared_docs),
            "memory_items": memory_items,
            "has_house": house is not None,
            "verify": verify,
        }

    async def verify(self, tenant_id: int, name: str) -> dict[str, Any]:
        payload = await self.decrypt(tenant_id, name)
        counts = payload.get("counts") or {}
        return {
            "ok": True,
            "name": name,
            "tenant_id": int(tenant_id),
            "key_version": int(payload.get("key_version") or 0),
            "space": payload.get("space"),
            "exported_at": payload.get("exported_at"),
            "ledger_rows": int(counts.get("ledger_rows", len(payload.get("ledger") or []))),
            "docs": int(counts.get("docs", len(payload.get("docs") or []))),
            "has_house": bool(counts.get("has_house", payload.get("house") is not None)),
        }
