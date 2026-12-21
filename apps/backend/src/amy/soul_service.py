"""Amy 系统级 SOUL 的不可变版本服务：seed、读取、预览、创建、回滚、审计。"""

from __future__ import annotations

import difflib
from datetime import datetime
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from src.models import AmySoulVersion, PluginAudit, User

from .soul import (
    SEED_NOTE,
    SOUL_MAX_CHARS,
    SOUL_NOTE_MAX_CHARS,
    SoulDocument,
    load_seed_soul,
    make_soul_document,
    next_soul_version,
)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def serialize_soul_version(row: AmySoulVersion) -> dict[str, Any]:
    return {
        "version": row.version,
        "revision": row.revision,
        "sha256": row.sha256,
        "note": row.note,
        "is_active": bool(row.is_active),
        "created_by": row.created_by,
        "created_at": _iso(row.created_at),
    }


class AmySoulService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def _latest(self) -> AmySoulVersion | None:
        result = await self.db.execute(
            select(AmySoulVersion)
            .order_by(AmySoulVersion.revision.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def _active(self) -> AmySoulVersion | None:
        result = await self.db.execute(
            select(AmySoulVersion)
            .where(AmySoulVersion.is_active.is_(True))
            .order_by(AmySoulVersion.revision.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def ensure_seed(self) -> AmySoulVersion:
        """空库写入仓库种子；已有版本绝不覆盖。"""
        latest = await self._latest()
        if latest is not None:
            return latest
        seed = load_seed_soul()
        row = AmySoulVersion(
            version=seed.version,
            revision=1,
            content=seed.content,
            sha256=seed.sha256,
            note=SEED_NOTE,
            is_active=True,
        )
        self.db.add(row)
        try:
            await self.db.commit()
        except IntegrityError:
            await self.db.rollback()
            latest = await self._latest()
            if latest is not None:
                return latest
            raise
        await self.db.refresh(row)
        return row

    async def current_snapshot(self) -> SoulDocument:
        row = await self._active()
        if row is None:
            raise HTTPException(
                status_code=503, detail="Amy SOUL 当前没有可用版本，请检查数据库初始化"
            )
        return SoulDocument(version=row.version, content=row.content, sha256=row.sha256)

    async def view(self) -> dict[str, Any]:
        active = await self._active()
        if active is None:
            raise HTTPException(
                status_code=503, detail="Amy SOUL 当前没有可用版本，请检查数据库初始化"
            )
        rows = (
            await self.db.execute(
                select(AmySoulVersion).order_by(AmySoulVersion.revision.desc())
            )
        ).scalars().all()
        return {
            "version": active.version,
            "revision": active.revision,
            "sha256": active.sha256,
            "content": active.content,
            "versions": [serialize_soul_version(row) for row in rows],
        }

    def _clean_content(self, content: str) -> str:
        text = (content or "").strip()
        if not text:
            raise HTTPException(status_code=422, detail="SOUL 内容不能为空")
        if len(text) > SOUL_MAX_CHARS:
            raise HTTPException(
                status_code=422, detail=f"SOUL 内容不能超过 {SOUL_MAX_CHARS} 字符"
            )
        return text

    def _clean_note(self, note: str) -> str:
        text = (note or "").strip()
        if len(text) > SOUL_NOTE_MAX_CHARS:
            raise HTTPException(
                status_code=422, detail=f"变更说明不能超过 {SOUL_NOTE_MAX_CHARS} 字符"
            )
        return text

    async def preview(self, content: str) -> dict[str, Any]:
        active = await self._active()
        if active is None:
            raise HTTPException(
                status_code=503, detail="Amy SOUL 当前没有可用版本，请检查数据库初始化"
            )
        text = self._clean_content(content)
        diff = "\n".join(
            difflib.unified_diff(
                active.content.splitlines(),
                text.splitlines(),
                fromfile=f"v{active.version}",
                tofile="preview",
                lineterm="",
            )
        )
        return {
            "base_version": active.version,
            "changed": text != active.content,
            "diff": diff,
            "sha256": make_soul_document(active.version, text).sha256,
        }

    async def _append_version(
        self,
        user: User,
        *,
        content: str,
        note: str,
        base_version: str,
        rolled_back_to: str | None = None,
    ) -> dict[str, Any]:
        latest = await self._latest()
        if latest is None:
            latest = await self.ensure_seed()
        if base_version != latest.version:
            raise HTTPException(
                status_code=409,
                detail=f"SOUL 版本冲突：当前最新版本 {latest.version}，提交基线 {base_version}",
            )
        document = make_soul_document(next_soul_version(latest.version), content)
        if document.sha256 == latest.sha256:
            raise HTTPException(status_code=409, detail="SOUL 内容与当前版本相同")
        active_rows = (
            await self.db.execute(
                select(AmySoulVersion).where(AmySoulVersion.is_active.is_(True))
            )
        ).scalars().all()
        for row in active_rows:
            row.is_active = False
        row = AmySoulVersion(
            version=document.version,
            revision=latest.revision + 1,
            content=document.content,
            sha256=document.sha256,
            note=note,
            is_active=True,
            created_by=user.id,
        )
        self.db.add(row)
        await self.db.flush()
        action = "soul_version"
        detail: dict[str, Any] = {
            "version": row.version,
            "revision": row.revision,
            "note": note,
        }
        if rolled_back_to:
            action = "soul_rollback"
            detail["rolled_back_to"] = rolled_back_to
        self.db.add(
            PluginAudit(
                tenant_id=user.tenant_id,
                user_id=user.id,
                profile="amy-soul",
                action=action,
                target=f"v{row.version}",
                status="ok",
                detail=detail,
            )
        )
        try:
            await self.db.commit()
        except IntegrityError as exc:
            await self.db.rollback()
            raise HTTPException(
                status_code=409, detail="SOUL 版本冲突，请刷新后重试"
            ) from exc
        await self.db.refresh(row)
        return serialize_soul_version(row)

    async def create_version(
        self, user: User, *, content: str, note: str, base_version: str
    ) -> dict[str, Any]:
        text = self._clean_content(content)
        clean_note = self._clean_note(note) or "更新 Amy 的原则"
        return await self._append_version(
            user,
            content=text,
            note=clean_note,
            base_version=base_version,
        )

    async def rollback(
        self,
        user: User,
        *,
        target_version: str,
        base_version: str,
        note: str = "",
    ) -> dict[str, Any]:
        latest = await self._latest()
        if latest is None:
            latest = await self.ensure_seed()
        if base_version != latest.version:
            raise HTTPException(
                status_code=409,
                detail=f"SOUL 版本冲突：当前最新版本 {latest.version}，提交基线 {base_version}",
            )
        target = (
            await self.db.execute(
                select(AmySoulVersion).where(AmySoulVersion.version == target_version)
            )
        ).scalar_one_or_none()
        if target is None:
            raise HTTPException(status_code=404, detail="SOUL 版本不存在")
        if target.content == latest.content:
            raise HTTPException(status_code=409, detail="目标版本与当前版本内容相同")
        clean_note = self._clean_note(note) or f"回滚到 v{target.version}"
        return await self._append_version(
            user,
            content=target.content,
            note=clean_note,
            base_version=base_version,
            rolled_back_to=target.version,
        )
