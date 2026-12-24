"""Per-user memory LLM extraction budget + daily usage helpers."""

from __future__ import annotations

import os
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession

from src.models import PersonalMemoryUsage, User
from src.user.preferences import user_memory_preferences

from .typed import ensure_aware, now_utc

DEFAULT_DAILY_LLM_LIMIT = 20


def memory_llm_env_enabled() -> bool:
    return os.environ.get("AMETRINE_MEMORY_LLM", "1") != "0"


def user_local_day_key(user: User | None, now: datetime | None = None) -> str:
    prefs = getattr(user, "preferences", None) or {}
    personal = prefs.get("personal") if isinstance(prefs, dict) else None
    tz_name = str((personal or {}).get("timezone") or "Asia/Shanghai")
    try:
        tz = ZoneInfo(tz_name)
    except Exception:  # noqa: BLE001 invalid tz falls back to default product timezone
        tz = ZoneInfo("Asia/Shanghai")
    stamp = ensure_aware(now) or now_utc()
    return stamp.astimezone(tz).date().isoformat()


async def try_consume_memory_llm_call(
    db: AsyncSession,
    *,
    tenant_id: int,
    user: User | None,
    now: datetime | None = None,
) -> tuple[bool, str]:
    """Reserve one LLM extraction call for the user's local day.

    Returns (allowed, reason). When disallowed the caller must use rule fallback only.
    """
    prefs = user_memory_preferences(user)
    if not bool(prefs.get("llm_extraction", True)):
        return False, "disabled"
    if not memory_llm_env_enabled():
        return False, "env_disabled"
    limit = int(prefs.get("daily_llm_limit", DEFAULT_DAILY_LLM_LIMIT) or 0)
    if limit <= 0:
        return False, "disabled"
    if user is None:
        return False, "no_user"
    day = user_local_day_key(user, now)
    row = await db.get(PersonalMemoryUsage, (int(tenant_id), int(user.id), day))
    if row is None:
        row = PersonalMemoryUsage(
            tenant_id=int(tenant_id),
            user_id=int(user.id),
            day=day,
            llm_calls=0,
        )
        db.add(row)
    if int(row.llm_calls or 0) >= limit:
        return False, "daily_limit"
    row.llm_calls = int(row.llm_calls or 0) + 1
    row.updated_at = now_utc()
    await db.commit()
    return True, ""


async def memory_llm_status(
    db: AsyncSession,
    *,
    tenant_id: int,
    user: User | None,
    now: datetime | None = None,
) -> dict[str, object]:
    prefs = user_memory_preferences(user)
    limit = int(prefs.get("daily_llm_limit", DEFAULT_DAILY_LLM_LIMIT) or 0)
    enabled = bool(prefs.get("llm_extraction", True)) and memory_llm_env_enabled() and limit > 0
    day = user_local_day_key(user, now)
    used = 0
    if user is not None:
        row = await db.get(PersonalMemoryUsage, (int(tenant_id), int(user.id), day))
        used = int(row.llm_calls or 0) if row is not None else 0
    return {
        "enabled": enabled,
        "daily_limit": limit,
        "used_today": used,
        "remaining": max(0, limit - used) if enabled else 0,
        "day": day,
    }
