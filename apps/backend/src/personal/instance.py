"""个人实例清单（可携带）：聚合个人实例组成与既有导出入口，不泄漏秘密字段。"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.models import PersonalCompanion, PersonalMemoryItem, User

from .charter import PersonalCharterService
from .service import PersonalService

_SECRET_HINTS = ("password", "token", "secret")


def _public_preferences(value: Any) -> Any:
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in value.items():
            name = str(key)
            if any(hint in name.lower() for hint in _SECRET_HINTS):
                continue
            out[name] = _public_preferences(item)
        return out
    if isinstance(value, list):
        return [_public_preferences(item) for item in value]
    return value


async def build_instance_manifest(
    db: AsyncSession, user: User, tenant_id: int, service: PersonalService
) -> dict[str, Any]:
    tid = int(tenant_id)
    charter_view = await PersonalCharterService(db).view(tid)
    charter = charter_view.get("charter")
    settings = await service.settings(user.id)
    verify = await service.verify(tid)
    memory_total = int(
        await db.scalar(
            select(func.count())
            .select_from(PersonalMemoryItem)
            .where(PersonalMemoryItem.tenant_id == tid)
        )
        or 0
    )
    memory_active = int(
        await db.scalar(
            select(func.count())
            .select_from(PersonalMemoryItem)
            .where(
                PersonalMemoryItem.tenant_id == tid,
                PersonalMemoryItem.status == "active",
            )
        )
        or 0
    )
    companions = (
        await db.execute(
            select(PersonalCompanion)
            .where(PersonalCompanion.tenant_id == tid)
            .order_by(PersonalCompanion.created_at.asc())
        )
    ).scalars().all()
    errors = verify.get("errors") or []
    return {
        "format": "ametrine.instance.v1",
        "version": 1,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "tenant_id": tid,
        "owner": {"id": user.id, "name": user.name},
        "charter": {
            "configured": charter is not None,
            "revision": charter.get("revision") if charter else None,
            "sha256": charter.get("sha256") if charter else None,
            "content": charter.get("content") if charter else None,
            "note": charter.get("note") if charter else "",
            "version_count": len(charter_view.get("versions") or []),
        },
        "settings": settings,
        "preferences": _public_preferences(user.preferences or {}),
        "ledger": {
            "events": int(verify.get("rows") or 0),
            "verify": {
                "verdict": verify.get("verdict"),
                "errors": len(errors),
            },
            "export_endpoint": "/api/personal/ledger/export",
            "format": "application/x-ndjson",
        },
        "memory": {
            "total": memory_total,
            "active": memory_active,
            "export_endpoint": "/api/personal/memory/export",
            "format": "application/json",
        },
        "companions": {
            "count": len(companions),
            "items": [
                {
                    "id": row.companion_id,
                    "name": row.name,
                    "archived": row.archived_at is not None,
                }
                for row in companions
            ],
        },
        "exports": [
            {
                "component": "ledger",
                "method": "GET",
                "endpoint": "/api/personal/ledger/export",
                "format": "application/x-ndjson",
            },
            {
                "component": "memory",
                "method": "GET",
                "endpoint": "/api/personal/memory/export",
                "format": "application/json",
            },
            {
                "component": "instance_manifest",
                "method": "GET",
                "endpoint": "/api/personal/instance/manifest",
                "format": "application/json",
            },
        ],
    }
