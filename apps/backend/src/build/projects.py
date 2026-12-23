"""用户可见项目（BuildWorkspace）的单一解析入口。

每任务临时 worktree 与用户可见项目共用 `build_workspace` 表，但带有
`meta["worktree_of"]`。凡是列表/默认项目/PA/Mobile 解析都必须经过这里，
避免某个调用方漏掉过滤把内部执行目录当作用户项目。
"""

from __future__ import annotations

from typing import Any, Iterable

from sqlalchemy import select

from src.models import BuildWorkspace, User


def is_internal_workspace(row: Any) -> bool:
    meta = getattr(row, "meta", None) or {}
    return isinstance(meta, dict) and bool(meta.get("worktree_of"))


def pick_visible_workspace(rows: Iterable[Any]):
    """按传入顺序取首个非内部 worktree 的项目。"""
    for row in rows:
        if not is_internal_workspace(row):
            return row
    return None


async def list_projects(db, user: User) -> list[BuildWorkspace]:
    rows = (
        await db.execute(
            select(BuildWorkspace)
            .where(BuildWorkspace.user_id == user.id)
            .order_by(
                BuildWorkspace.updated_at.desc(),
                BuildWorkspace.created_at.desc(),
            )
        )
    ).scalars().all()
    return [row for row in rows if not is_internal_workspace(row)]


async def resolve_default_project(db, user: User) -> BuildWorkspace | None:
    """最近使用的用户可见项目；绝不返回内部 worktree。"""
    return pick_visible_workspace(await list_projects(db, user))
