"""移动端任务产物：只读列表与文本内容预览，沿用 Build 的 workspace 路径校验。"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import PurePosixPath
from typing import Any
from uuid import UUID

import anyio
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.build import files
from src.models import Artifact, BuildWorkspace, User
from src.pa.service import PaTaskService

from . import views

TEXT_SUFFIXES = frozenset(
    {
        ".md", ".markdown", ".txt", ".json", ".csv", ".tsv", ".log", ".yaml",
        ".yml", ".toml", ".ini", ".cfg", ".py", ".js", ".jsx", ".ts", ".tsx",
        ".html", ".htm", ".css", ".scss", ".sql", ".sh", ".xml",
    }
)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _previewable(path: str) -> bool:
    return PurePosixPath(path).suffix.lower() in TEXT_SUFFIXES


def _artifact_projection(row: Artifact) -> dict[str, Any]:
    return views.project_artifact({
        "id": str(row.id),
        "title": row.title or PurePosixPath(row.path).name,
        "path": row.path,
        "kind": row.kind,
        "size": row.size,
        "created_at": _iso(row.created_at),
        "previewable": _previewable(row.path),
    })


async def _task_session_id(db: AsyncSession, user: User, task_id: str) -> UUID:
    detail = await PaTaskService(db).get_task(user, task_id)
    raw = detail.get("build_session_id")
    if not raw:
        raise HTTPException(status_code=404, detail="任务还没有关联的产物")
    try:
        return UUID(str(raw))
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="任务产物不存在") from exc


async def _artifact_row(
    db: AsyncSession, user: User, session_id: UUID, artifact_id: str
) -> Artifact:
    try:
        aid = UUID(str(artifact_id))
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="产物不存在") from exc
    row = (
        await db.execute(
            select(Artifact).where(
                Artifact.id == aid,
                Artifact.session_id == session_id,
                Artifact.user_id == user.id,
                Artifact.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="产物不存在")
    return row


async def list_task_artifacts(
    db: AsyncSession, user: User, task_id: str
) -> dict[str, Any]:
    session_id = await _task_session_id(db, user, task_id)
    rows = (
        await db.execute(
            select(Artifact)
            .where(
                Artifact.session_id == session_id,
                Artifact.user_id == user.id,
                Artifact.deleted_at.is_(None),
            )
            .order_by(Artifact.created_at.desc(), Artifact.path)
        )
    ).scalars().all()
    items = [_artifact_projection(row) for row in rows]
    return {"items": items, "count": len(items)}


async def task_artifact_content(
    db: AsyncSession, user: User, task_id: str, artifact_id: str
) -> dict[str, Any]:
    session_id = await _task_session_id(db, user, task_id)
    row = await _artifact_row(db, user, session_id, artifact_id)
    workspace = await db.get(BuildWorkspace, row.workspace_id)
    if workspace is None or workspace.user_id != user.id:
        raise HTTPException(status_code=404, detail="产物不存在")
    try:
        content = await anyio.to_thread.run_sync(files.read_content, workspace, row.path)
    except files.WorkspaceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return views.project_artifact_content({
        "id": str(row.id),
        "title": row.title or PurePosixPath(row.path).name,
        "path": row.path,
        "size": content.get("size") or row.size,
        "binary": bool(content.get("binary")),
        "truncated": bool(content.get("truncated")),
        "content": content.get("content"),
    })
