"""PA 任务模板：内置只读模板 + 用户自定义模板（按用户隔离）。"""

from __future__ import annotations

from typing import Any, Optional
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from src.models import PaTaskTemplate, User

from .delivery import resolve_contract

DISPATCH_MODES = ("auto", "existing_session", "new_session", "new_worktree")

BUILTIN_TEMPLATES: tuple[dict[str, Any], ...] = (
    {
        "id": "standard",
        "name": "标准任务",
        "instructions": "",
        "acceptance": [],
        "default_dispatch_mode": "auto",
        "deliverable_preset": "standard",
        "builtin": True,
    },
    {
        "id": "deep_research",
        "name": "深度研究",
        "instructions": (
            "任务模板：深度研究。请多来源检索、对比与事实核验，区分已证实/推断/未知，"
            "输出带来源链接或引用编号的结构化研究报告与可执行结论。"
        ),
        "acceptance": [],
        "default_dispatch_mode": "auto",
        "deliverable_preset": "standard",
        "builtin": True,
    },
)

_BUILTIN_BY_ID = {item["id"]: item for item in BUILTIN_TEMPLATES}


def _clean_acceptance(values: Any) -> list[str]:
    if not isinstance(values, list):
        return []
    out: list[str] = []
    for item in values[:40]:
        text = " ".join(str(item or "").split())
        if text and text not in out:
            out.append(text[:400])
    return out


def _clean_dispatch_mode(value: Any) -> str:
    mode = str(value or "auto").strip()
    if mode not in DISPATCH_MODES:
        raise HTTPException(status_code=422, detail="default_dispatch_mode 不合法")
    return mode


def _clean_deliverable_preset(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    resolve_contract(text)
    return text


def _snapshot(payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": payload["id"],
        "name": payload["name"],
        "instructions": payload.get("instructions") or "",
        "acceptance": list(payload.get("acceptance") or []),
        "default_dispatch_mode": payload.get("default_dispatch_mode") or "auto",
        "deliverable_preset": payload.get("deliverable_preset"),
        "builtin": bool(payload.get("builtin")),
    }


def serialize_template(row: PaTaskTemplate) -> dict[str, Any]:
    return _snapshot(
        {
            "id": str(row.id),
            "name": row.name,
            "instructions": row.instructions or "",
            "acceptance": list(row.acceptance or []),
            "default_dispatch_mode": row.default_dispatch_mode or "auto",
            "deliverable_preset": row.deliverable_preset,
            "builtin": False,
        }
    )


def _tenant_matches(user: User, row: PaTaskTemplate) -> bool:
    user_tid = getattr(user, "tenant_id", None)
    row_tid = getattr(row, "tenant_id", None)
    if user_tid is None or row_tid is None:
        return True
    return int(row_tid) == int(user_tid)


async def list_templates(db: AsyncSession, user: User) -> list[dict[str, Any]]:
    out = [_snapshot(dict(item)) for item in BUILTIN_TEMPLATES]
    rows = (
        await db.execute(
            select(PaTaskTemplate)
            .where(PaTaskTemplate.user_id == user.id)
            .order_by(PaTaskTemplate.created_at.asc(), PaTaskTemplate.name.asc())
        )
    ).scalars().all()
    out.extend(serialize_template(row) for row in rows if _tenant_matches(user, row))
    return out


async def _load_owned(db: AsyncSession, user: User, template_id: str) -> PaTaskTemplate:
    try:
        uid = UUID(str(template_id))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=404, detail="模板不存在") from exc
    row = await db.get(PaTaskTemplate, uid)
    if (
        row is None
        or int(row.user_id) != int(user.id)
        or not _tenant_matches(user, row)
    ):
        raise HTTPException(status_code=404, detail="模板不存在")
    return row


async def get_template(db: AsyncSession, user: User, template_id: str) -> dict[str, Any]:
    key = str(template_id or "").strip()
    if key in _BUILTIN_BY_ID:
        return _snapshot(dict(_BUILTIN_BY_ID[key]))
    row = await _load_owned(db, user, key)
    return serialize_template(row)


async def snapshot_for_dispatch(
    db: AsyncSession, user: User, template_id: Optional[str]
) -> Optional[dict[str, Any]]:
    if not template_id:
        return None
    return await get_template(db, user, template_id)


def sanitize_snapshot(raw: Any) -> Optional[dict[str, Any]]:
    """Accept a client-provided template snapshot without trusting arbitrary keys."""
    if not isinstance(raw, dict):
        return None
    name = " ".join(str(raw.get("name") or "").split())[:120]
    if not name:
        return None
    return {
        "id": str(raw.get("id") or "")[:64] or None,
        "name": name,
        "instructions": str(raw.get("instructions") or "")[:20000],
        "acceptance": _clean_acceptance(raw.get("acceptance")),
        "default_dispatch_mode": (
            str(raw.get("default_dispatch_mode") or "auto")
            if str(raw.get("default_dispatch_mode") or "auto") in DISPATCH_MODES
            else "auto"
        ),
        "deliverable_preset": raw.get("deliverable_preset") if raw.get("deliverable_preset") in ("standard", "code_change", "report") else None,
        "builtin": bool(raw.get("builtin")),
    }


async def create_template(db: AsyncSession, user: User, body: Any) -> dict[str, Any]:
    name = " ".join(str(body.name or "").split())[:120]
    if not name:
        raise HTTPException(status_code=422, detail="模板名称不能为空")
    if name in {item["name"] for item in BUILTIN_TEMPLATES}:
        raise HTTPException(status_code=409, detail="模板名称与内置模板重复")
    row = PaTaskTemplate(
        user_id=user.id,
        tenant_id=getattr(user, "tenant_id", None),
        name=name,
        instructions=str(body.instructions or "").strip()[:20000],
        acceptance=_clean_acceptance(body.acceptance),
        default_dispatch_mode=_clean_dispatch_mode(body.default_dispatch_mode),
        deliverable_preset=_clean_deliverable_preset(body.deliverable_preset),
    )
    db.add(row)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(status_code=409, detail="模板名称已存在") from exc
    await db.refresh(row)
    return serialize_template(row)


async def update_template(
    db: AsyncSession, user: User, template_id: str, body: Any
) -> dict[str, Any]:
    if str(template_id or "") in _BUILTIN_BY_ID:
        raise HTTPException(status_code=403, detail="内置模板只读")
    row = await _load_owned(db, user, template_id)
    fields = getattr(body, "model_fields_set", set())
    if "name" in fields and body.name is not None:
        name = " ".join(str(body.name).split())[:120]
        if not name:
            raise HTTPException(status_code=422, detail="模板名称不能为空")
        if name in {item["name"] for item in BUILTIN_TEMPLATES}:
            raise HTTPException(status_code=409, detail="模板名称与内置模板重复")
        row.name = name
    if "instructions" in fields and body.instructions is not None:
        row.instructions = str(body.instructions).strip()[:20000]
    if "acceptance" in fields and body.acceptance is not None:
        row.acceptance = _clean_acceptance(body.acceptance)
    if "default_dispatch_mode" in fields and body.default_dispatch_mode is not None:
        row.default_dispatch_mode = _clean_dispatch_mode(body.default_dispatch_mode)
    if "deliverable_preset" in fields:
        row.deliverable_preset = _clean_deliverable_preset(body.deliverable_preset)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(status_code=409, detail="模板名称已存在") from exc
    await db.refresh(row)
    return serialize_template(row)


async def delete_template(db: AsyncSession, user: User, template_id: str) -> dict[str, Any]:
    if str(template_id or "") in _BUILTIN_BY_ID:
        raise HTTPException(status_code=403, detail="内置模板只读")
    row = await _load_owned(db, user, template_id)
    row_id = str(row.id)
    await db.delete(row)
    await db.commit()
    return {"ok": True, "id": row_id}
