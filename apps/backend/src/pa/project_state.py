"""PA 项目状态：append-only pa_project_log 与可重建 pa_project_state 投影。

审计与权限约定：
* pa_project_log 只追加，不改不删；确认/拒绝/替代/编辑都追加新事件。
* ProjectState 是纯归约结果，可由日志完整重建；确认区只包含 applied/已确认条目，
  candidate 不进入 confirmed 视图与 Build brief。
* 不存完整 transcript；checkpoint 只存摘要、结构化事实与来源指针。
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from src.models import PaProjectLog, PaProjectState

MAX_RECENT_CHANGES = 10
MAX_STATE_ITEMS = 50
MAX_CHECKPOINT_SUMMARY = 4000


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def empty_state() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "focus": "",
        "brief": "",
        "decisions": [],
        "constraints": [],
        "open_loops": [],
        "next_steps": [],
        "notes": [],
        "recent_changes": [],
        "links": {
            "primary_session_id": None,
            "sessions": [],
            "work_items": [],
        },
        "last_review": None,
    }


def _as_uuid(value: Any) -> Optional[UUID]:
    if isinstance(value, UUID):
        return value
    if not value:
        return None
    try:
        return UUID(str(value))
    except (TypeError, ValueError):
        return None


def _append_unique(items: list[dict[str, Any]], entry: dict[str, Any], *, key: str = "log_id", limit: int = MAX_STATE_ITEMS) -> list[dict[str, Any]]:
    items = [item for item in items if item.get(key) != entry.get(key)]
    items.append(entry)
    return items[-limit:]


def _find_log(logs: list[PaProjectLog], log_id: Any) -> Optional[PaProjectLog]:
    if log_id is None:
        return None
    for row in logs:
        if int(row.id) == int(log_id):
            return row
    return None


def _entry_from_log(row: PaProjectLog) -> dict[str, Any]:
    payload = row.payload or {}
    return {
        "log_id": int(row.id),
        "text": str(payload.get("text") or row.summary or "").strip(),
        "source": row.source or {},
        "actor": row.actor or "system",
        "created_at": row.created_at.isoformat() if row.created_at else now_iso(),
    }


def reduce_logs(workspace_id: Any, logs: list[PaProjectLog]) -> dict[str, Any]:
    """纯归约：按日志顺序重放，输出确认区 ProjectState。"""
    state = empty_state()
    sessions: dict[str, dict[str, Any]] = {}
    work_items: dict[str, dict[str, Any]] = {}
    # 条目以目标 log_id 为键追踪确认状态
    target_logs: dict[int, PaProjectLog] = {}
    rejected: set[int] = set()

    def add_confirmed(kind: str, row: PaProjectLog, *, replace_log_id: Optional[int] = None) -> None:
        bucket = {
            "decision": "decisions",
            "constraint": "constraints",
            "open_loop": "open_loops",
            "next_step": "next_steps",
            "note": "notes",
        }[kind]
        entry = _entry_from_log(row)
        entries = state[bucket]
        if replace_log_id is not None:
            entries = [item for item in entries if item.get("log_id") != int(replace_log_id)]
        state[bucket] = _append_unique(entries, entry)

    for row in logs:
        kind = str(row.kind or "")
        status = str(row.status or "applied")
        payload = row.payload or {}
        source = row.source or {}
        if kind == "checkpoint":
            if row.session_id is not None:
                sid = str(row.session_id)
                sessions[sid] = {
                    "session_id": sid,
                    "last_checkpoint_log_id": int(row.id),
                    "last_seq": source.get("to_seq"),
                    "summary": (row.summary or "")[:300],
                    "at": row.created_at.isoformat() if row.created_at else now_iso(),
                }
                changes = list(state.get("recent_changes") or [])
                changes.append(
                    {
                        "log_id": int(row.id),
                        "session_id": sid,
                        "run_id": str(row.run_id) if row.run_id else source.get("run_id"),
                        "summary": (row.summary or "")[:400],
                        "changed_files": list(payload.get("changed_files") or [])[:12],
                        "artifacts_count": len(payload.get("artifacts") or []),
                        "open_interactions": len(
                            [
                                item
                                for item in payload.get("interactions") or []
                                if isinstance(item, dict) and item.get("status") == "pending"
                            ]
                        ),
                        "source": source,
                        "at": row.created_at.isoformat() if row.created_at else now_iso(),
                    }
                )
                state["recent_changes"] = changes[-MAX_RECENT_CHANGES:]
            continue
        if kind == "project_review":
            state["last_review"] = {
                "log_id": int(row.id),
                "summary": (row.summary or "")[:MAX_CHECKPOINT_SUMMARY],
                "payload": payload,
                "created_at": row.created_at.isoformat() if row.created_at else now_iso(),
            }
            continue
        if kind == "work_item_event":
            task_id = str(row.task_id or payload.get("task_id") or "")
            if task_id:
                work_items[task_id] = {
                    "task_id": task_id,
                    "title": payload.get("title") or "",
                    "event": payload.get("event") or "",
                    "session_id": str(row.session_id) if row.session_id else None,
                    "at": row.created_at.isoformat() if row.created_at else now_iso(),
                }
            continue
        if kind in ("note", "decision", "constraint", "open_loop", "next_step"):
            target_logs[int(row.id)] = row
            if status == "applied":
                add_confirmed(kind, row)
            continue
        if kind == "confirm":
            target = _find_log(logs, row.target_log_id)
            if target is None:
                continue
            target_logs[int(target.id)] = target
            if int(target.id) in rejected:
                continue
            if target.kind in ("note", "decision", "constraint", "open_loop", "next_step"):
                # confirm 事件可带 user 编辑后的 text：生成替代条目
                if target.kind in ("decision", "constraint") or status == "applied":
                    normalized_kind = target.kind
                    synthetic = PaProjectLog(
                        id=target.id,
                        workspace_id=target.workspace_id,
                        user_id=target.user_id,
                        tenant_id=target.tenant_id,
                        session_id=target.session_id,
                        run_id=target.run_id,
                        task_id=target.task_id,
                        kind=normalized_kind,
                        status="applied",
                        summary=target.summary,
                        payload={**dict(target.payload or {}), **({"text": payload["text"]} if payload.get("text") else {})},
                        source=target.source or {},
                        actor=target.actor or "system",
                        created_at=target.created_at,
                    )
                    add_confirmed(normalized_kind, synthetic)
            continue
        if kind == "reject":
            if row.target_log_id is not None:
                rejected.add(int(row.target_log_id))
                # 从确认区移除目标若曾被确认
                target = _find_log(logs, row.target_log_id)
                kind_of_target = target.kind if target is not None else payload.get("kind")
                bucket = {
                    "decision": "decisions",
                    "constraint": "constraints",
                    "open_loop": "open_loops",
                    "next_step": "next_steps",
                    "note": "notes",
                }.get(str(kind_of_target))
                if bucket:
                    state[bucket] = [
                        item
                        for item in state[bucket]
                        if item.get("log_id") != int(row.target_log_id)
                    ]
            continue
        if kind == "supersede":
            if row.target_log_id is not None:
                target = _find_log(logs, row.target_log_id)
                bucket = None
                if target is not None:
                    bucket = {
                        "decision": "decisions",
                        "constraint": "constraints",
                        "open_loop": "open_loops",
                        "next_step": "next_steps",
                        "note": "notes",
                    }.get(str(target.kind))
                elif payload.get("kind"):
                    bucket = {
                        "decision": "decisions",
                        "constraint": "constraints",
                        "open_loop": "open_loops",
                        "next_step": "next_steps",
                        "note": "notes",
                    }.get(str(payload.get("kind")))
                if bucket:
                    state[bucket] = [
                        item
                        for item in state[bucket]
                        if item.get("log_id") != int(row.target_log_id)
                    ]
            if payload.get("kind") and payload.get("text"):
                synthetic = _entry_from_log(row)
                synthetic["text"] = str(payload.get("text") or "").strip()
                bucket = {
                    "decision": "decisions",
                    "constraint": "constraints",
                    "open_loop": "open_loops",
                    "next_step": "next_steps",
                    "note": "notes",
                }.get(str(payload.get("kind")))
                if bucket:
                    state[bucket] = _append_unique(state[bucket], synthetic)
            continue
        if kind == "user_edit":
            if payload.get("text") and payload.get("kind"):
                synthetic = _entry_from_log(row)
                synthetic["text"] = str(payload.get("text") or "").strip()
                bucket = {
                    "decision": "decisions",
                    "constraint": "constraints",
                    "open_loop": "open_loops",
                    "next_step": "next_steps",
                    "note": "notes",
                }.get(str(payload.get("kind")))
                if bucket:
                    if row.target_log_id is not None:
                        # 替代被编辑条目
                        state[bucket] = [
                            item
                            for item in state[bucket]
                            if item.get("log_id") != int(row.target_log_id)
                        ]
                    state[bucket] = _append_unique(state[bucket], synthetic)
            continue

    state["links"]["sessions"] = list(sessions.values())
    state["links"]["work_items"] = list(work_items.values())
    # 保持最近修改顺序的稳定输出
    for bucket in ("decisions", "constraints", "open_loops", "next_steps", "notes"):
        state[bucket] = state[bucket][-MAX_STATE_ITEMS:]
    return state


async def load_logs(db: AsyncSession, workspace_id: UUID) -> list[PaProjectLog]:
    rows = (
        await db.execute(
            select(PaProjectLog)
            .where(PaProjectLog.workspace_id == workspace_id)
            .order_by(PaProjectLog.id.asc())
        )
    ).scalars().all()
    return list(rows)


async def pending_candidates(db: AsyncSession, workspace_id: UUID) -> list[PaProjectLog]:
    """尚未被确认/拒绝/替代的候选日志行。"""
    logs = await load_logs(db, workspace_id)
    resolved: set[int] = set()
    for row in logs:
        if row.kind in ("confirm", "reject", "supersede") and row.status == "applied":
            if row.target_log_id is not None:
                resolved.add(int(row.target_log_id))
    return [
        row
        for row in logs
        if row.status == "candidate" and int(row.id) not in resolved
    ]


async def rebuild_project_state(
    db: AsyncSession,
    workspace_id: UUID,
    *,
    user_id: Optional[int] = None,
    tenant_id: Optional[int] = None,
    updated_by: Optional[int] = None,
    commit: bool = True,
) -> PaProjectState:
    """从日志重建 ProjectState；内容变化才递增 revision。

    commit=False 时只 flush，留给调用方在同一事务里提交（例如理解簇写入）。
    """
    logs = await load_logs(db, workspace_id)
    state = reduce_logs(workspace_id, logs)
    row = await db.get(
        PaProjectState, workspace_id, with_for_update=True
    )
    if row is None:
        row = PaProjectState(
            workspace_id=workspace_id,
            user_id=int(user_id) if user_id is not None else int(logs[0].user_id if logs else 0),
            tenant_id=tenant_id,
            revision=1,
            state=state,
            updated_by=updated_by if updated_by is not None else user_id,
        )
        db.add(row)
        if commit:
            await db.commit()
            await db.refresh(row)
        else:
            await db.flush()
        return row
    if (row.state or {}) != state:
        row.state = state
        row.revision = int(row.revision or 0) + 1
        row.updated_by = updated_by if updated_by is not None else row.updated_by
        row.updated_at = datetime.now(timezone.utc)
        if commit:
            await db.commit()
            await db.refresh(row)
        else:
            await db.flush()
    return row


async def append_project_log(
    db: AsyncSession,
    *,
    workspace_id: UUID,
    user_id: Optional[int],
    kind: str,
    status: str = "applied",
    summary: Optional[str] = None,
    payload: Optional[dict[str, Any]] = None,
    source: Optional[dict[str, Any]] = None,
    actor: str = "system",
    target_log_id: Optional[int] = None,
    dedupe_key: Optional[str] = None,
    session_id: Optional[UUID] = None,
    run_id: Optional[UUID] = None,
    task_id: Optional[UUID] = None,
    tenant_id: Optional[int] = None,
    updated_by: Optional[int] = None,
    rebuild: bool = True,
    commit: bool = True,
) -> tuple[PaProjectLog, PaProjectState | None]:
    """追加日志；dedupe_key 命中则返回已有行（不重复写）。

    commit=False 时只 flush 不提交，调用方可在同一事务内完成审计/投影等写入；
    此时 dedupe_key 只做事务内预查，不做 IntegrityError 回滚重查。
    """
    if dedupe_key:
        existing = (
            await db.execute(
                select(PaProjectLog).where(
                    PaProjectLog.workspace_id == workspace_id,
                    PaProjectLog.dedupe_key == dedupe_key,
                )
            )
        ).scalar_one_or_none()
        if existing is not None:
            return existing, None
    row = PaProjectLog(
        workspace_id=workspace_id,
        user_id=int(user_id) if user_id is not None else 0,
        tenant_id=tenant_id,
        session_id=session_id,
        run_id=run_id,
        task_id=task_id,
        kind=kind[:32],
        status=status[:16],
        summary=(summary or "")[:MAX_CHECKPOINT_SUMMARY] or None,
        payload=dict(payload or {}),
        source=dict(source or {}),
        actor=actor[:32],
        target_log_id=target_log_id,
        dedupe_key=dedupe_key[:255] if dedupe_key else None,
    )
    db.add(row)
    if commit:
        try:
            await db.commit()
            await db.refresh(row)
        except IntegrityError:
            await db.rollback()
            existing = (
                await db.execute(
                    select(PaProjectLog).where(
                        PaProjectLog.workspace_id == workspace_id,
                        PaProjectLog.dedupe_key == dedupe_key,
                    )
                )
            ).scalar_one()
            return existing, None
    else:
        await db.flush()
    state_row = None
    if rebuild:
        try:
            state_row = await rebuild_project_state(
                db,
                workspace_id,
                user_id=user_id,
                tenant_id=tenant_id,
                updated_by=updated_by if updated_by is not None else user_id,
                commit=commit,
            )
        except Exception:  # noqa: BLE001 投影失败不丢日志；可后续 rebuild
            if commit:
                await db.rollback()
            else:
                raise
    return row, state_row


def serialize_log(row: PaProjectLog) -> dict[str, Any]:
    return {
        "id": int(row.id),
        "workspace_id": str(row.workspace_id),
        "session_id": str(row.session_id) if row.session_id else None,
        "run_id": str(row.run_id) if row.run_id else None,
        "task_id": str(row.task_id) if row.task_id else None,
        "kind": row.kind,
        "status": row.status,
        "summary": row.summary or "",
        "payload": row.payload or {},
        "source": row.source or {},
        "actor": row.actor,
        "target_log_id": int(row.target_log_id) if row.target_log_id else None,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


def serialize_state(row: Optional[PaProjectState], workspace_id: UUID) -> dict[str, Any]:
    state = dict(row.state or {}) if row is not None else empty_state()
    return {
        "workspace_id": str(workspace_id),
        "revision": int(row.revision) if row is not None else 0,
        "updated_at": row.updated_at.isoformat() if row is not None and row.updated_at else None,
        "state": state,
    }
