"""用户可见项目（BuildWorkspace）的单一解析入口。

每任务临时 worktree 与用户可见项目共用 `build_workspace` 表，但带有
`meta["worktree_of"]`。凡是列表/默认项目/PA/Build/Mobile/Amy 解析都必须经过
这里：可见集合=未归档且非内部 worktree 的用户项目；`meta.agent_default`
等历史标记只作兼容元数据，不参与过滤或排序。
"""

from __future__ import annotations

from typing import Any, Iterable

from sqlalchemy import select

from src.models import BuildWorkspace, User


def is_internal_workspace(row: Any) -> bool:
    meta = getattr(row, "meta", None) or {}
    if getattr(row, "kind", None) == "worktree":
        return True
    return isinstance(meta, dict) and bool(meta.get("worktree_of"))


def is_archived_workspace(row: Any) -> bool:
    return getattr(row, "archived_at", None) is not None


def pick_visible_workspace(rows: Iterable[Any], *, include_archived: bool = False):
    """按传入顺序取首个非内部 worktree（且未归档）的项目。"""
    for row in rows:
        if is_internal_workspace(row):
            continue
        if not include_archived and is_archived_workspace(row):
            continue
        return row
    return None


async def list_projects(
    db, user: User, *, include_archived: bool = False
) -> list[BuildWorkspace]:
    stmt = select(BuildWorkspace).where(BuildWorkspace.user_id == user.id)
    tenant_id = getattr(user, "tenant_id", None)
    if tenant_id is not None:
        stmt = stmt.where(BuildWorkspace.tenant_id == tenant_id)
    rows = (
        await db.execute(
            stmt.order_by(
                BuildWorkspace.updated_at.desc(),
                BuildWorkspace.created_at.desc(),
            )
        )
    ).scalars().all()
    return [
        row
        for row in rows
        if not is_internal_workspace(row)
        and (include_archived or not is_archived_workspace(row))
    ]


async def resolve_default_project(db, user: User) -> BuildWorkspace | None:
    """最近使用的用户可见（未归档）项目；绝不返回内部 worktree。"""
    return pick_visible_workspace(await list_projects(db, user))
