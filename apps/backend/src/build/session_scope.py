"""BuildSession 可见性规则：隐藏 surface（如 Amy 的 agent 会话）与按查看者过滤。

Amy 等 surface 的隐藏会话复用 BuildSession 作为执行记录，但不属于 Build 的
用户可见工作区列表/项目主会话候选。这里集中一份判定，避免各入口各写一遍。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import func
from sqlalchemy.sql.elements import ColumnElement

from src.models import BuildSession

HIDDEN_SESSION_SURFACES: tuple[str, ...] = ("amy",)


def session_surface(session: Any) -> str:
    meta = getattr(session, "meta", None)
    if not isinstance(meta, dict):
        return ""
    return str(meta.get("surface") or "")


def is_hidden_session(session: Any) -> bool:
    return session_surface(session) in HIDDEN_SESSION_SURFACES


def not_hidden_session_clause() -> ColumnElement[bool]:
    """SQL 过滤隐藏 surface；meta 为 NULL/缺 surface 的旧会话可见。"""
    surface = func.coalesce(BuildSession.meta["surface"].astext, "")
    return ~surface.in_(HIDDEN_SESSION_SURFACES)
