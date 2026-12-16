from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.models import (
    Artifact,
    BuildEvent,
    BuildRun,
    BuildSession,
    BuildWorkspace,
    PaAttention,
    PaEvidence,
    PaNotification,
    PaTask,
    PaTaskEvent,
    PaTaskInput,
    PaTaskReport,
    PluginAudit,
    User,
)
from src.user.auth.service import is_admin

from .dto import (
    AttentionRespondIn,
    AttentionToolIn,
    ContextReadIn,
    EvidenceIn,
    IslaMemoryIn,
    IslaProposeIn,
    TaskControlIn,
    TaskReportIn,
    TaskSpecIn,
)

TERMINAL_STAGES = {"done", "cancelled"}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _uuid(value: Any, label: str) -> UUID:
    try:
        return value if isinstance(value, UUID) else UUID(str(value))
    except (ValueError, AttributeError, TypeError) as exc:
        raise HTTPException(status_code=404, detail=f"{label}不存在") from exc


def _clean_lines(values: list[Any] | None) -> list[str]:
    return [str(item).strip() for item in (values or []) if str(item).strip()]


def _task_prompt(task: PaTask) -> str:
    lines = [f"PA 任务：{task.title}", f"目标：{task.goal}"]
    if task.acceptance:
        lines.append("验收标准：")
        lines.extend(f"- {item}" for item in task.acceptance)
    lines.append(
        "完成后请通过 pa_task_report 提交结构化报告（state=ready/failed/blocked/waiting，"
        "附 summary/evidence）；需要用户决定时通过 pa_task_attention 创建注意力，"
        "有产物/验证证据时通过 pa_evidence_add 追加。"
    )
    return "\n".join(lines)


def serialize_task_event(row: PaTaskEvent) -> dict[str, Any]:
    return {
        "id": row.id,
        "seq": row.seq,
        "type": row.type,
        "payload": row.payload or {},
        "created_at": _iso(row.created_at),
    }


def serialize_input(row: PaTaskInput) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "task_id": str(row.task_id),
        "request_id": row.request_id,
        "kind": row.kind,
        "text": row.text,
        "attachments": row.attachments or [],
        "context_refs": row.context_refs or [],
        "status": row.status,
        "delivered_at": _iso(row.delivered_at),
        "read_at": _iso(row.read_at),
        "created_at": _iso(row.created_at),
        "finished_at": _iso(row.finished_at),
        "meta": row.meta or {},
    }


def serialize_report(row: PaTaskReport) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "task_id": str(row.task_id),
        "run_id": str(row.run_id) if row.run_id else None,
        "state": row.state,
        "summary": row.summary or "",
        "evidence": row.evidence or {},
        "attention_id": str(row.attention_id) if row.attention_id else None,
        "usage": row.usage or {},
        "next_action": row.next_action,
        "source": row.source,
        "created_at": _iso(row.created_at),
    }


def serialize_attention(row: PaAttention) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "task_id": str(row.task_id),
        "user_id": row.user_id,
        "kind": row.kind,
        "human_action": row.human_action or "",
        "details": row.details or {},
        "options": row.options or [],
        "status": row.status,
        "reply_to": row.reply_to,
        "response": row.response,
        "expires_at": _iso(row.expires_at),
        "created_at": _iso(row.created_at),
        "answered_at": _iso(row.answered_at),
    }


def serialize_evidence(row: PaEvidence) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "task_id": str(row.task_id),
        "run_id": str(row.run_id) if row.run_id else None,
        "kind": row.kind,
        "ref": row.ref,
        "hash": row.hash,
        "summary": row.summary,
        "meta": row.meta or {},
        "created_at": _iso(row.created_at),
    }


def serialize_notification(row: PaNotification) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "task_id": str(row.task_id) if row.task_id else None,
        "attention_id": str(row.attention_id) if row.attention_id else None,
        "kind": row.kind,
        "dedupe_key": row.dedupe_key,
        "status": row.status,
        "title": row.title,
        "body": row.body,
        "payload": row.payload or {},
        "created_at": _iso(row.created_at),
        "sent_at": _iso(row.sent_at),
    }


class PaTaskService:
    def __init__(self, relation_db: AsyncSession):
        self.db = relation_db

    # ── 读取 ──────────────────────────────────────────────────────────
    async def _load_task(self, user: User, task_id: str, *, lock: bool = False) -> PaTask:
        uid = _uuid(task_id, "任务")
        stmt = select(PaTask).where(PaTask.id == uid)
        if lock:
            stmt = stmt.with_for_update()
        row = (await self.db.execute(stmt)).scalar_one_or_none()
        if row is None or row.user_id != user.id:
            raise HTTPException(status_code=404, detail="任务不存在")
        return row

    async def _session_for(self, task: PaTask) -> BuildSession | None:
        if not task.build_session_id:
            return None
        return await self.db.get(BuildSession, task.build_session_id)

    async def _latest_report(self, task_id: UUID) -> PaTaskReport | None:
        return (
            await self.db.execute(
                select(PaTaskReport)
                .where(PaTaskReport.task_id == task_id)
                .order_by(PaTaskReport.created_at.desc(), PaTaskReport.id.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

    async def _pending_attentions(self, task_id: UUID) -> list[PaAttention]:
        return list(
            (
                await self.db.execute(
                    select(PaAttention)
                    .where(
                        PaAttention.task_id == task_id,
                        PaAttention.status == "pending",
                    )
                    .order_by(PaAttention.created_at.asc())
                )
            ).scalars().all()
        )

    async def _derive_stage(
        self,
        task: PaTask,
        session: BuildSession | None,
        latest_report: PaTaskReport | None,
        pending: list[PaAttention],
    ) -> str:
        if (task.meta or {}).get("control_stopped"):
            return "cancelled"
        if (task.meta or {}).get("manually_done"):
            return "done"
        if pending:
            return "needs_you"
        if session is not None and session.status == "interrupted":
            return "interrupted"
        if (task.meta or {}).get("awaiting_new_report"):
            return "working"
        if session is not None and session.status in ("running", "waiting"):
            return "working"
        if latest_report is not None:
            state = latest_report.state
            if state == "waiting":
                if latest_report.attention_id:
                    att = await self.db.get(PaAttention, latest_report.attention_id)
                    if att is not None and att.status == "answered":
                        return "working"
                    if att is not None and att.status == "cancelled":
                        return "working"
                return "needs_you"
            if state == "progress":
                return "working"
            if state == "ready":
                return "review_ready"
            if state == "blocked":
                return "blocked"
            if state == "failed":
                return "failed"
            if state == "dropped":
                return "cancelled"
        if session is not None:
            if session.status == "failed":
                return "failed"
            if session.status in ("running", "waiting"):
                return "working"
            if session.status == "idle" and (task.meta or {}).get("had_run"):
                # run 已结束但适配层还没生成报告：仍算 working，等报告落账。
                return "working"
        return "queued"

    async def _refresh_stage(
        self,
        task: PaTask,
        *,
        reason: str | None = None,
        commit: bool = True,
    ) -> str:
        session = await self._session_for(task)
        latest_report = await self._latest_report(task.id)
        pending = await self._pending_attentions(task.id)
        new_stage = await self._derive_stage(task, session, latest_report, pending)
        old = task.stage
        if new_stage != old:
            task.stage = new_stage
            task.updated_at = _now()
            await self._append_event(
                task.id,
                "task/stage",
                {
                    "from": old,
                    "to": new_stage,
                    "reason": reason or "",
                    "report_id": str(latest_report.id) if latest_report else None,
                },
                commit=False,
            )
            if commit:
                await self.db.commit()
                await self.db.refresh(task)
        elif commit:
            await self.db.commit()
        return new_stage

    @staticmethod
    def allowed_actions(stage: str, pending: list[PaAttention] | None = None) -> list[str]:
        pending = pending or []
        if stage in TERMINAL_STAGES:
            return []
        if stage == "queued":
            return ["stop"]
        if stage == "working":
            return ["steer", "stop"]
        if stage == "needs_you":
            if pending and any(item.kind in ("question", "approval") for item in pending):
                return ["answer", "stop"]
            return ["continue", "stop"]
        if stage == "interrupted":
            return ["continue", "stop"]
        if stage == "failed":
            return ["retry", "stop"]
        if stage == "blocked":
            return ["continue", "stop"]
        if stage == "review_ready":
            return ["continue", "done", "stop"]
        return []

    async def _serialize_task(self, task: PaTask, *, detail: bool = False) -> dict[str, Any]:
        session = await self._session_for(task)
        latest_report = await self._latest_report(task.id)
        pending = await self._pending_attentions(task.id)
        stage = task.stage
        stage_detail = ""
        if stage == "needs_you" and pending:
            stage_detail = pending[0].kind
        elif latest_report is not None and latest_report.state == "waiting" and not pending:
            stage_detail = "review"
        actions = self.allowed_actions(stage, pending)
        out: dict[str, Any] = {
            "id": str(task.id),
            "title": task.title,
            "goal": task.goal,
            "acceptance": task.acceptance or [],
            "origin": task.origin or {},
            "project_ref": task.project_ref or {},
            "context_refs": task.context_refs or [],
            "context_truncated": bool((task.meta or {}).get("context_truncated")),
            "capability_profile": task.capability_profile,
            "model_binding": task.model_binding,
            "budget": task.budget or {},
            "approval_policy": task.approval_policy,
            "proactive": task.proactive,
            "stage": stage,
            "stage_detail": stage_detail,
            "allowed_actions": actions,
            "build_session_id": str(task.build_session_id) if task.build_session_id else None,
            "build_session_status": session.status if session else None,
            "latest_report": serialize_report(latest_report) if latest_report else None,
            "pending_attention": serialize_attention(pending[0]) if pending else None,
            "created_at": _iso(task.created_at),
            "updated_at": _iso(task.updated_at),
            "ended_at": _iso(task.ended_at),
            "meta": {
                k: v
                for k, v in (task.meta or {}).items()
                if k in ("last_error", "context_truncated", "had_run")
            },
        }
        if detail:
            reports = (
                await self.db.execute(
                    select(PaTaskReport)
                    .where(PaTaskReport.task_id == task.id)
                    .order_by(PaTaskReport.created_at.desc(), PaTaskReport.id.desc())
                    .limit(30)
                )
            ).scalars().all()
            attentions = (
                await self.db.execute(
                    select(PaAttention)
                    .where(PaAttention.task_id == task.id)
                    .order_by(PaAttention.created_at.desc())
                    .limit(50)
                )
            ).scalars().all()
            events = (
                await self.db.execute(
                    select(PaTaskEvent)
                    .where(PaTaskEvent.task_id == task.id)
                    .order_by(PaTaskEvent.seq.desc())
                    .limit(10)
                )
            ).scalars().all()
            events = list(reversed(events))
            inputs = (
                await self.db.execute(
                    select(PaTaskInput)
                    .where(PaTaskInput.task_id == task.id)
                    .order_by(PaTaskInput.created_at.desc())
                    .limit(30)
                )
            ).scalars().all()
            evidence = (
                await self.db.execute(
                    select(PaEvidence)
                    .where(PaEvidence.task_id == task.id)
                    .order_by(PaEvidence.created_at.desc())
                    .limit(100)
                )
            ).scalars().all()
            out.update(
                {
                    "reports": [serialize_report(row) for row in reports],
                    "attentions": [serialize_attention(row) for row in attentions],
                    "events": [serialize_task_event(row) for row in events],
                    "inputs": [serialize_input(row) for row in inputs],
                    "evidence": [serialize_evidence(row) for row in evidence],
                }
            )
        return out

    async def _append_event(
        self,
        task_id: UUID,
        event_type: str,
        payload: dict[str, Any],
        *,
        commit: bool = True,
    ) -> PaTaskEvent:
        seq = int(
            (
                await self.db.execute(
                    select(func.coalesce(func.max(PaTaskEvent.seq), 0)).where(
                        PaTaskEvent.task_id == task_id
                    )
                )
            ).scalar_one()
        ) + 1
        row = PaTaskEvent(
            task_id=task_id,
            seq=seq,
            type=event_type[:64],
            payload=payload,
        )
        self.db.add(row)
        if commit:
            await self.db.commit()
            await self.db.refresh(row)
        return row

    async def _ensure_notification(
        self,
        *,
        user_id: int,
        task_id: UUID | None,
        attention_id: UUID | None,
        kind: str,
        dedupe_key: str,
        title: str,
        body: str,
        payload: dict[str, Any],
    ) -> PaNotification:
        existing = (
            await self.db.execute(
                select(PaNotification).where(PaNotification.dedupe_key == dedupe_key)
            )
        ).scalar_one_or_none()
        if existing is not None:
            return existing
        row = PaNotification(
            user_id=user_id,
            task_id=task_id,
            attention_id=attention_id,
            kind=kind,
            dedupe_key=dedupe_key[:255],
            status="pending",
            title=title[:200],
            body=body,
            payload=payload,
        )
        self.db.add(row)
        await self.db.flush()
        return row

    async def _withdraw_notification(self, dedupe_key: str) -> None:
        row = (
            await self.db.execute(
                select(PaNotification).where(PaNotification.dedupe_key == dedupe_key)
            )
        ).scalar_one_or_none()
        if row is not None and row.status == "pending":
            row.status = "withdrawn"
            row.updated_at = _now()

    # ── 任务创建与 Build 适配 ─────────────────────────────────────────
    async def _resolve_workspace(self, user: User, project_ref: dict[str, Any]) -> BuildWorkspace:
        project_id = (project_ref or {}).get("project_id") or (project_ref or {}).get("workspace_id")
        if project_id:
            try:
                uid = UUID(str(project_id))
            except ValueError as exc:
                raise HTTPException(status_code=404, detail="项目不存在") from exc
            row = await self.db.get(BuildWorkspace, uid)
            if row is None or row.user_id != user.id:
                raise HTTPException(status_code=404, detail="项目不存在")
            return row
        row = (
            await self.db.execute(
                select(BuildWorkspace)
                .where(BuildWorkspace.user_id == user.id)
                .order_by(BuildWorkspace.updated_at.desc(), BuildWorkspace.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if row is not None:
            return row
        from src.build.service import BuildService  # noqa: PLC0415

        return await BuildService(self.db).ensure_workspace(user)

    async def _create_task(
        self,
        user: User,
        spec: TaskSpecIn,
        *,
        start: bool = True,
        supervisor: Any = None,
    ) -> PaTask:
        workspace = await self._resolve_workspace(user, spec.project_ref)
        context_refs: list[dict[str, Any]] = []
        context_text = ""
        context_truncated = False
        if spec.context_refs:
            from src.build.context import ContextResolver  # noqa: PLC0415

            resolved = await ContextResolver(self.db).resolve(user, spec.context_refs)
            context_refs = resolved["refs"]
            context_text = resolved["text"]
            context_truncated = bool(resolved.get("truncated"))
        project_ref = {
            **dict(spec.project_ref or {}),
            "project_id": str(workspace.id),
            "project_name": workspace.name,
            "root_path": getattr(workspace, "root_path", "") or workspace.path,
            "workspace_mode": (spec.project_ref or {}).get("workspace_mode") or "existing",
        }
        task = PaTask(
            user_id=user.id,
            tenant_id=user.tenant_id,
            title=(spec.title or "任务").strip()[:200],
            goal=spec.goal.strip(),
            acceptance=_clean_lines(spec.acceptance),
            origin=dict(spec.origin or {}),
            project_ref=project_ref,
            context_refs=context_refs,
            context_text=context_text,
            capability_profile=spec.capability_profile,
            model_binding=spec.model_binding,
            budget=dict(spec.budget or {}),
            approval_policy=spec.approval_policy,
            proactive=spec.proactive,
            stage="queued",
            meta={
                "context_truncated": context_truncated,
                "project_id": str(workspace.id),
                "workspace_id": str(workspace.id),
                "workspace_mode": project_ref["workspace_mode"],
            },
        )
        self.db.add(task)
        await self.db.commit()
        await self.db.refresh(task)
        await self._append_event(
            task.id,
            "task/created",
            {
                "title": task.title,
                "goal": task.goal,
                "acceptance": task.acceptance,
                "project_ref": task.project_ref,
                "context_refs": task.context_refs,
                "capability_profile": task.capability_profile,
                "model_binding": task.model_binding,
                "approval_policy": task.approval_policy,
            },
        )
        from src.build.service import BuildService  # noqa: PLC0415

        build = BuildService(self.db)
        session = await build.create_session(
            user,
            title=task.title,
            kind="build",
            workspace_id=str(workspace.id),
        )
        session.task_id = task.id
        session.meta = {
            **(session.meta or {}),
            "task_id": str(task.id),
            "pa_task": True,
        }
        task.build_session_id = session.id
        prompt = _task_prompt(task)
        task.meta = {**(task.meta or {}), "initial_prompt": prompt}
        input_row = PaTaskInput(
            task_id=task.id,
            kind="prompt",
            text=prompt,
            context_refs=context_refs,
            status="pending",
        )
        self.db.add(input_row)
        await self.db.commit()
        await self.db.refresh(task)
        await self.db.refresh(input_row)
        await self._append_event(
            task.id,
            "task/input",
            {
                "input_id": str(input_row.id),
                "kind": "prompt",
                "text_len": len(prompt),
                "context_refs": context_refs,
            },
        )
        if start:
            await self.start_task(user, str(task.id), supervisor=supervisor, input_id=input_row.id)
            await self.db.refresh(task)
        return task

    async def start_task(
        self,
        user: User,
        task_id: str,
        *,
        supervisor: Any = None,
        input_id: UUID | None = None,
        prompt_override: str | None = None,
        kind: str = "prompt",
        context_text_override: str | None = None,
        context_refs_override: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        task = await self._load_task(user, task_id)
        if not task.build_session_id:
            raise HTTPException(status_code=409, detail="任务没有关联构建会话")
        session = await self.db.get(BuildSession, task.build_session_id)
        if session is None:
            raise HTTPException(status_code=409, detail="任务关联的构建会话不存在")
        if supervisor is None:
            from src.build.dsh import get_supervisor  # noqa: PLC0415

            supervisor = get_supervisor()
        prompt = prompt_override or (task.meta or {}).get("initial_prompt") or _task_prompt(task)
        context_refs = (
            context_refs_override
            if context_refs_override is not None
            else (task.context_refs or None)
        )
        context_text = (
            context_text_override
            if context_text_override is not None
            else (task.context_text or "")
        )
        try:
            result = await supervisor.start_turn(
                user,
                str(session.id),
                prompt,
                None,
                mode="queue",
                **(
                    {"context_refs": context_refs, "context_text": context_text}
                    if context_refs or context_text
                    else {}
                ),
            )
        except Exception as exc:  # noqa: BLE001
            task.meta = {**(task.meta or {}), "last_error": str(exc)[:2000]}
            task.stage = "failed"
            await self._append_event(
                task.id, "task/error", {"message": str(exc)[:2000], "phase": "start"}
            )
            await self.db.commit()
            return await self._serialize_task(task, detail=True)
        row_input = None
        if input_id is not None:
            row_input = await self.db.get(PaTaskInput, input_id)
        if row_input is None:
            row_input = PaTaskInput(
                task_id=task.id,
                kind=kind,
                text=prompt,
                context_refs=context_refs or [],
                status="delivered",
                delivered_at=_now(),
            )
            self.db.add(row_input)
        else:
            row_input.status = "delivered"
            row_input.delivered_at = _now()
        task.meta = {
            **(task.meta or {}),
            "had_run": True,
            "awaiting_new_report": True,
            "last_run_id": str(result.get("run_id") or ""),
        }
        task.stage = "working"
        task.updated_at = _now()
        await self.db.commit()
        await self._append_event(
            task.id,
            "task/run_started",
            {
                "session_id": str(session.id),
                "run_id": result.get("run_id"),
                "queued": bool(result.get("queued")),
                "input_id": str(row_input.id),
            },
        )
        await self._refresh_stage(task, reason="run_started")
        await self.db.refresh(task)
        return await self._serialize_task(task, detail=True)

    async def list_tasks(
        self,
        user: User,
        *,
        stage: str | None = None,
        project_id: str | None = None,
        q: str = "",
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        limit = max(1, min(int(limit), 200))
        offset = max(0, int(offset))
        conds = [PaTask.user_id == user.id]
        if stage:
            conds.append(PaTask.stage == stage)
        if project_id:
            try:
                conds.append(PaTask.project_ref["project_id"].astext == str(UUID(str(project_id))))
            except ValueError:
                conds.append(PaTask.project_ref["project_id"].astext == str(project_id))
        needle = (q or "").strip()
        if needle:
            esc = needle.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            conds.append(
                or_(
                    PaTask.title.ilike(f"%{esc}%", escape="\\"),
                    PaTask.goal.ilike(f"%{esc}%", escape="\\"),
                )
            )
        total = int(
            (
                await self.db.execute(
                    select(func.count()).select_from(PaTask).where(*conds)
                )
            ).scalar_one()
            or 0
        )
        rows = (
            await self.db.execute(
                select(PaTask)
                .where(*conds)
                .order_by(PaTask.created_at.desc(), PaTask.id.desc())
                .offset(offset)
                .limit(limit)
            )
        ).scalars().all()
        return {
            "items": [await self._serialize_task(row) for row in rows],
            "total": total,
            "has_more": offset + len(rows) < total,
            "limit": limit,
            "offset": offset,
        }

    async def get_task(self, user: User, task_id: str) -> dict[str, Any]:
        task = await self._load_task(user, task_id)
        await self._refresh_stage(task, reason="read")
        return await self._serialize_task(task, detail=True)

    async def timeline(
        self,
        user: User,
        task_id: str,
        *,
        before_seq: int | None = None,
        after_seq: int | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        task = await self._load_task(user, task_id)
        limit = max(1, min(int(limit), 500))
        if before_seq is not None and after_seq is not None:
            raise HTTPException(status_code=422, detail="before_seq 与 after_seq 不能同时使用")
        stmt = select(PaTaskEvent).where(PaTaskEvent.task_id == task.id)
        if before_seq is not None:
            rows = list(
                (
                    await self.db.execute(
                        stmt.where(PaTaskEvent.seq < int(before_seq))
                        .order_by(PaTaskEvent.seq.desc())
                        .limit(limit + 1)
                    )
                ).scalars().all()
            )
            has_more = len(rows) > limit
            rows = list(reversed(rows[:limit]))
        elif after_seq is not None and int(after_seq) > 0:
            rows = list(
                (
                    await self.db.execute(
                        stmt.where(PaTaskEvent.seq > int(after_seq))
                        .order_by(PaTaskEvent.seq.asc())
                        .limit(limit + 1)
                    )
                ).scalars().all()
            )
            has_more = len(rows) > limit
            rows = rows[:limit]
        else:
            rows = list(
                (
                    await self.db.execute(
                        stmt.order_by(PaTaskEvent.seq.desc()).limit(limit + 1)
                    )
                ).scalars().all()
            )
            has_more = len(rows) > limit
            rows = list(reversed(rows[:limit]))
        task_out = await self._serialize_task(task)
        return {
            "task": task_out,
            "events": [serialize_task_event(row) for row in rows],
            "has_more": has_more,
        }

    # ── 报告 / 注意力 / 证据 ─────────────────────────────────────────
    async def _create_attention_row(
        self,
        task: PaTask,
        *,
        kind: str,
        human_action: str,
        details: dict[str, Any] | None = None,
        options: list[Any] | None = None,
        reply_to: str | None = None,
        expires_at: datetime | None = None,
    ) -> PaAttention:
        row = PaAttention(
            task_id=task.id,
            user_id=task.user_id,
            kind=kind[:32],
            human_action=(human_action or "").strip()[:4000] or "需要你的决定",
            details=dict(details or {}),
            options=list(options or []),
            status="pending",
            reply_to=reply_to,
            expires_at=expires_at,
        )
        self.db.add(row)
        await self.db.commit()
        await self.db.refresh(row)
        await self._append_event(
            task.id, "task/attention", {"attention": serialize_attention(row)}
        )
        await self._ensure_notification(
            user_id=task.user_id,
            task_id=task.id,
            attention_id=row.id,
            kind=f"attention:{row.kind}",
            dedupe_key=f"attention:{row.id}",
            title=f"需要你：{task.title}",
            body=row.human_action,
            payload={"task_id": str(task.id), "attention_id": str(row.id), "kind": row.kind},
        )
        await self.db.commit()
        await self._refresh_stage(task, reason="attention_created")
        return row

    async def submit_report(
        self,
        task: PaTask,
        data: TaskReportIn | dict[str, Any],
        *,
        run_id: UUID | None = None,
        source: str = "worker",
    ) -> dict[str, Any]:
        payload = data if isinstance(data, TaskReportIn) else TaskReportIn.model_validate(data)
        attention: PaAttention | None = None
        if payload.attention_id:
            aid = _uuid(payload.attention_id, "注意力")
            attention = await self.db.get(PaAttention, aid)
            if attention is None or attention.task_id != task.id:
                raise HTTPException(status_code=404, detail="注意力不存在")
        if payload.state == "waiting" and attention is None:
            pending = await self._pending_attentions(task.id)
            if pending:
                attention = pending[0]
            else:
                attention = await self._create_attention_row(
                    task,
                    kind="review",
                    human_action=payload.next_action or payload.summary or "需要你确认任务结果",
                    details={"report_summary": payload.summary, "state": payload.state},
                    options=[{"value": "continue", "label": "继续"}, {"value": "done", "label": "完成"}],
                )
        if (task.meta or {}).get("awaiting_new_report"):
            task.meta = {
                k: v for k, v in (task.meta or {}).items() if k != "awaiting_new_report"
            }
        if run_id is None:
            latest_run = (
                await self.db.execute(
                    select(BuildRun)
                    .join(BuildSession, BuildSession.id == BuildRun.session_id)
                    .where(BuildSession.task_id == task.id)
                    .order_by(BuildRun.started_at.desc(), BuildRun.id.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if latest_run is not None:
                run_id = latest_run.id
        row = PaTaskReport(
            task_id=task.id,
            run_id=run_id,
            state=payload.state,
            summary=payload.summary or "",
            evidence=dict(payload.evidence or {}),
            attention_id=attention.id if attention else None,
            usage=dict(payload.usage or {}),
            next_action=payload.next_action,
            source=source,
        )
        self.db.add(row)
        await self.db.commit()
        await self.db.refresh(row)
        await self._append_event(
            task.id, "task/report", {"report": serialize_report(row)}
        )
        if payload.state in ("ready", "failed", "blocked"):
            await self._ensure_notification(
                user_id=task.user_id,
                task_id=task.id,
                attention_id=row.attention_id,
                kind=f"report:{payload.state}",
                dedupe_key=f"report:{row.id}",
                title=f"任务{payload.state}：{task.title}",
                body=payload.summary or "",
                payload={"task_id": str(task.id), "report_id": str(row.id), "state": payload.state},
            )
            await self.db.commit()
        await self._refresh_stage(task, reason=f"report:{payload.state}")
        return serialize_report(row)

    async def record_run_finished(
        self,
        session_id: UUID | str,
        run_id: UUID | str | None,
        *,
        status: str,
        error: str | None = None,
    ) -> dict[str, Any] | None:
        sid = _uuid(session_id, "构建会话")
        session = await self.db.get(BuildSession, sid)
        if session is None or not getattr(session, "task_id", None):
            return None
        task = await self.db.get(PaTask, session.task_id)
        if task is None:
            return None
        rid = _uuid(run_id, "运行") if run_id else None
        if rid is not None:
            existing = (
                await self.db.execute(
                    select(PaTaskReport)
                    .where(
                        PaTaskReport.task_id == task.id,
                        PaTaskReport.run_id == rid,
                        PaTaskReport.source == "worker",
                    )
                    .order_by(PaTaskReport.created_at.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if existing is not None and existing.state in ("ready", "failed", "blocked"):
                await self._refresh_stage(task, reason="run_finished_existing_report")
                return serialize_report(existing)
        artifacts = (
            await self.db.execute(
                select(Artifact)
                .where(Artifact.session_id == sid)
                .order_by(Artifact.created_at.desc())
                .limit(50)
            )
        ).scalars().all()
        latest_assistant = (
            await self.db.execute(
                select(BuildEvent)
                .where(
                    BuildEvent.session_id == sid,
                    BuildEvent.type == "assistant/message",
                )
                .order_by(BuildEvent.seq.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        summary = str((session.meta or {}).get("last_assistant") or "")
        usage: dict[str, Any] = {}
        if latest_assistant is not None:
            data = (latest_assistant.payload or {}).get("data") or {}
            if isinstance(data, dict):
                if not summary:
                    summary = str(data.get("text") or "")
                if isinstance(data.get("usage"), dict):
                    usage = data["usage"]
        if not summary:
            summary = "任务已结束" if status == "done" else (error or "任务未成功结束")
        success = status == "done"
        if (task.meta or {}).get("awaiting_new_report"):
            task.meta = {
                k: v for k, v in (task.meta or {}).items() if k != "awaiting_new_report"
            }
        report = PaTaskReport(
            task_id=task.id,
            run_id=rid,
            state="ready" if success else "failed",
            summary=summary[:8000],
            evidence={
                "artifacts": [
                    {
                        "id": str(a.id),
                        "path": a.path,
                        "title": a.title,
                        "kind": a.kind,
                        "size": a.size,
                        "sha256": a.sha256,
                    }
                    for a in artifacts
                ]
            },
            usage=usage,
            next_action=None if success else "查看失败原因后重试或继续",
            source="adapter",
        )
        self.db.add(report)
        await self.db.commit()
        await self.db.refresh(report)
        await self._append_event(
            task.id, "task/report", {"report": serialize_report(report)}
        )
        await self._ensure_notification(
            user_id=task.user_id,
            task_id=task.id,
            attention_id=None,
            kind=f"report:{report.state}",
            dedupe_key=f"report:{report.id}",
            title=f"任务{'完成' if success else '失败'}：{task.title}",
            body=report.summary,
            payload={"task_id": str(task.id), "report_id": str(report.id), "state": report.state},
        )
        await self.db.commit()
        await self._refresh_stage(task, reason=f"run_finished:{status}")
        return serialize_report(report)

    async def create_attention(
        self,
        task: PaTask,
        data: AttentionToolIn | dict[str, Any],
    ) -> dict[str, Any]:
        payload = data if isinstance(data, AttentionToolIn) else AttentionToolIn.model_validate(data)
        row = await self._create_attention_row(
            task,
            kind=payload.kind,
            human_action=payload.human_action,
            details=payload.details,
            options=payload.options,
            reply_to=payload.reply_to,
            expires_at=payload.expires_at,
        )
        return serialize_attention(row)

    async def list_attention(
        self,
        user: User,
        *,
        status: str | None = None,
        task_id: str | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        limit = max(1, min(int(limit), 200))
        conds = [PaAttention.user_id == user.id]
        if status:
            conds.append(PaAttention.status == status)
        if task_id:
            conds.append(PaAttention.task_id == _uuid(task_id, "任务"))
        rows = (
            await self.db.execute(
                select(PaAttention)
                .where(*conds)
                .order_by(PaAttention.created_at.desc())
                .limit(limit)
            )
        ).scalars().all()
        tasks = {}
        if rows:
            task_rows = (
                await self.db.execute(
                    select(PaTask).where(PaTask.id.in_({row.task_id for row in rows}))
                )
            ).scalars().all()
            tasks = {row.id: row for row in task_rows}
        items = []
        for row in rows:
            out = serialize_attention(row)
            task = tasks.get(row.task_id)
            if task is not None:
                out["task_title"] = task.title
                out["task_stage"] = task.stage
                out["build_session_id"] = str(task.build_session_id) if task.build_session_id else None
            items.append(out)
        return {"items": items, "total": len(items)}

    async def mark_attention_answered(
        self,
        attention_id: UUID | str,
        response: dict[str, Any],
    ) -> dict[str, Any] | None:
        aid = _uuid(attention_id, "注意力")
        row = await self.db.get(PaAttention, aid)
        if row is None:
            return None
        if row.status == "answered":
            return serialize_attention(row)
        row.status = "answered"
        row.response = response
        row.answered_at = _now()
        await self._withdraw_notification(f"attention:{row.id}")
        await self._append_event(
            row.task_id,
            "task/attention_answered",
            {"attention_id": str(row.id), "kind": row.kind, "response": response},
        )
        task = await self.db.get(PaTask, row.task_id)
        if task is not None:
            await self._refresh_stage(task, reason="attention_answered")
        else:
            await self.db.commit()
        return serialize_attention(row)

    async def mark_attention_closed(
        self,
        attention_id: UUID | str,
        *,
        status: str = "cancelled",
        response: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        aid = _uuid(attention_id, "注意力")
        row = await self.db.get(PaAttention, aid)
        if row is None or row.status != "pending":
            return serialize_attention(row) if row else None
        row.status = status if status in ("expired", "cancelled") else "cancelled"
        row.response = response or {}
        row.answered_at = _now()
        await self._withdraw_notification(f"attention:{row.id}")
        await self._append_event(
            row.task_id,
            "task/attention_closed",
            {"attention_id": str(row.id), "kind": row.kind, "status": row.status},
        )
        task = await self.db.get(PaTask, row.task_id)
        if task is not None:
            await self._refresh_stage(task, reason=f"attention_{row.status}")
        else:
            await self.db.commit()
        return serialize_attention(row)

    @staticmethod
    def _normalize_attention_response(
        row: PaAttention, body: AttentionRespondIn
    ) -> dict[str, Any]:
        resp = dict(body.response or {})
        if row.kind == "approval":
            outcome = body.outcome or resp.get("outcome") or body.option
            aliases = {
                "allow": "allowed-once",
                "allowed": "allowed-once",
                "允许": "allowed-once",
                "允许一次": "allowed-once",
                "reject": "rejected",
                "deny": "rejected",
                "拒绝": "rejected",
                "cancel": "cancelled",
                "取消": "cancelled",
            }
            outcome = aliases.get(str(outcome), outcome)
            if outcome not in ("allowed-once", "rejected", "cancelled"):
                raise HTTPException(
                    status_code=422,
                    detail="审批结果只能是 allowed-once / rejected / cancelled",
                )
            return {"outcome": outcome}
        if row.kind == "question":
            if resp.get("cancelled") is True or body.option == "cancelled":
                return {"cancelled": True}
            answers = resp.get("answers") if isinstance(resp.get("answers"), list) else None
            if answers is None and body.answers is not None:
                answers = body.answers
            if answers is None:
                questions = (row.details or {}).get("questions") or []
                first = questions[0] if questions and isinstance(questions[0], dict) else {}
                qid = str(first.get("id") or "q0")
                value = body.answer if body.answer is not None else body.option
                if value is None:
                    raise HTTPException(status_code=422, detail="回答需要 answers 或 answer")
                if body.option:
                    answers = [{"id": qid, "selected": [body.option]}]
                else:
                    answers = [{"id": qid, "selected": [], "custom": str(value)}]
            return {"answers": answers}
        return resp

    async def respond_attention(
        self,
        user: User,
        attention_id: str,
        body: AttentionRespondIn,
        *,
        supervisor: Any = None,
    ) -> dict[str, Any]:
        aid = _uuid(attention_id, "注意力")
        row = await self.db.get(PaAttention, aid)
        if row is None or row.user_id != user.id:
            raise HTTPException(status_code=404, detail="注意力不存在")
        if row.status != "pending":
            raise HTTPException(status_code=409, detail="该注意力已处理")
        task = await self.db.get(PaTask, row.task_id)
        if task is None:
            raise HTTPException(status_code=404, detail="任务不存在")
        if row.reply_to and task.build_session_id:
            from src.build.dsh import get_supervisor  # noqa: PLC0415

            if supervisor is None:
                supervisor = get_supervisor()
            normalized = self._normalize_attention_response(row, body)
            try:
                await supervisor.respond_interaction(
                    user, str(task.build_session_id), row.reply_to, normalized
                )
            except RuntimeError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            await self.db.refresh(row)
            if row.status == "pending":
                # hook 没跑（例如旧路径）时补一次落库
                await self.mark_attention_answered(row.id, normalized)
                await self.db.refresh(row)
            return serialize_attention(row)
        response = dict(body.response or {})
        if body.outcome:
            response["outcome"] = body.outcome
        if body.option:
            response["option"] = body.option
        if body.answer is not None:
            response["answer"] = body.answer
        if body.answers is not None:
            response["answers"] = body.answers
        out = await self.mark_attention_answered(row.id, response)
        return out or serialize_attention(row)

    async def add_evidence(
        self,
        task: PaTask,
        data: EvidenceIn | dict[str, Any],
        *,
        run_id: UUID | None = None,
    ) -> dict[str, Any]:
        payload = data if isinstance(data, EvidenceIn) else EvidenceIn.model_validate(data)
        row = PaEvidence(
            task_id=task.id,
            run_id=run_id,
            kind=payload.kind[:32],
            ref=(payload.ref or "")[:1024] or None,
            hash=(payload.hash or "")[:64] or None,
            summary=payload.summary,
            meta=dict(payload.meta or {}),
        )
        self.db.add(row)
        await self.db.commit()
        await self.db.refresh(row)
        await self._append_event(
            task.id, "task/evidence", {"evidence": serialize_evidence(row)}
        )
        return serialize_evidence(row)

    async def context_read(self, task: PaTask, data: ContextReadIn | dict[str, Any]) -> dict[str, Any]:
        payload = data if isinstance(data, ContextReadIn) else ContextReadIn.model_validate(data)
        text = task.context_text or ""
        total = len(text)
        offset = max(0, int(payload.offset))
        limit = max(1, min(int(payload.limit), 20000))
        chunk = text[offset : offset + limit]
        return {
            "task_id": str(task.id),
            "refs": task.context_refs or [],
            "total": total,
            "offset": offset,
            "limit": limit,
            "has_more": offset + len(chunk) < total,
            "text": chunk,
        }

    # ── 控制 ─────────────────────────────────────────────────────────
    async def control_task(
        self,
        user: User,
        task_id: str,
        body: TaskControlIn,
        *,
        supervisor: Any = None,
    ) -> dict[str, Any]:
        task = await self._load_task(user, task_id, lock=True)
        session = await self._session_for(task)
        pending = await self._pending_attentions(task.id)
        latest_report = await self._latest_report(task.id)
        stage = await self._derive_stage(task, session, latest_report, pending)
        if task.stage != stage:
            task.stage = stage
        allowed = self.allowed_actions(stage, pending)
        if body.action not in allowed:
            raise HTTPException(
                status_code=409,
                detail=f"当前阶段 {stage} 不允许动作 {body.action}（允许：{', '.join(allowed) or '无'}）",
            )
        if body.action == "done":
            task.meta = {**(task.meta or {}), "manually_done": True}
            task.ended_at = _now()
            task.stage = "done"
            for item in pending:
                await self.mark_attention_closed(item.id, status="cancelled", response={"resolved_by": "done"})
            await self._append_event(
                task.id, "task/control", {"action": "done", "request_id": body.request_id}
            )
            await self.db.commit()
            await self._refresh_stage(task, reason="control:done")
            await self.db.refresh(task)
            return await self._serialize_task(task, detail=True)

        if body.action == "stop":
            if session is not None:
                from src.build.dsh import get_supervisor  # noqa: PLC0415

                sup = supervisor or get_supervisor()
                try:
                    await sup.cancel_session(user, str(session.id))
                except Exception:  # noqa: BLE001 取消要尽量落账
                    pass
            task.meta = {**(task.meta or {}), "control_stopped": True}
            task.ended_at = _now()
            task.stage = "cancelled"
            for item in pending:
                await self.mark_attention_closed(item.id, status="cancelled", response={"reason": "stop"})
            await self._append_event(
                task.id, "task/control", {"action": "stop", "request_id": body.request_id}
            )
            await self.db.commit()
            await self._refresh_stage(task, reason="control:stop")
            await self.db.refresh(task)
            return await self._serialize_task(task, detail=True)

        if session is None or not task.build_session_id:
            raise HTTPException(status_code=409, detail="任务没有关联构建会话")
        if supervisor is None:
            from src.build.dsh import get_supervisor  # noqa: PLC0415

            supervisor = get_supervisor()
        input_text = (body.text or "").strip()
        kind = body.action
        prompt: str
        context_refs: list[dict[str, Any]] | None = None
        context_text = ""
        try:
            if body.action == "steer":
                prompt = input_text
                mode = "steer" if stage == "working" else "queue"
                result = await supervisor.start_turn(
                    user, str(session.id), prompt, None, mode=mode
                )
            elif body.action == "continue":
                if stage == "interrupted":
                    result = await supervisor.continue_session(user, str(session.id))
                    prompt = input_text or "继续完成中断的任务，先检查工作区与 git 状态。"
                else:
                    prompt = input_text or "请继续完成该任务，检查当前工作区状态并继续；完成后提交 pa_task_report。"
                    context_refs = task.context_refs or None
                    context_text = task.context_text or ""
                    result = await supervisor.start_turn(
                        user,
                        str(session.id),
                        prompt,
                        None,
                        mode="queue",
                        **(
                            {"context_refs": context_refs, "context_text": context_text}
                            if context_refs or context_text
                            else {}
                        ),
                    )
            elif body.action == "retry":
                prompt = input_text or (task.meta or {}).get("initial_prompt") or _task_prompt(task)
                context_refs = task.context_refs or None
                context_text = task.context_text or ""
                result = await supervisor.start_turn(
                    user,
                    str(session.id),
                    prompt,
                    None,
                    mode="queue",
                    **(
                        {"context_refs": context_refs, "context_text": context_text}
                        if context_refs or context_text
                        else {}
                    ),
                )
            else:
                raise HTTPException(status_code=422, detail="不支持的控制动作")
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001
            message = str(exc)
            status = 409 if "正在运行" in message or "不能继续" in message else 503
            raise HTTPException(status_code=status, detail=message) from exc
        input_row = PaTaskInput(
            task_id=task.id,
            request_id=body.request_id,
            kind=kind,
            text=prompt,
            context_refs=context_refs or [],
            status="delivered",
            delivered_at=_now(),
            meta={"control_action": body.action},
        )
        self.db.add(input_row)
        if (task.meta or {}).get("control_stopped"):
            task.meta = {k: v for k, v in (task.meta or {}).items() if k != "control_stopped"}
        task.meta = {
            **(task.meta or {}),
            "had_run": True,
            "awaiting_new_report": True,
            "last_run_id": str(result.get("run_id") or ""),
        }
        task.stage = "working"
        task.updated_at = _now()
        await self.db.commit()
        await self.db.refresh(input_row)
        await self._append_event(
            task.id,
            "task/input",
            {
                "input_id": str(input_row.id),
                "kind": kind,
                "text_len": len(prompt),
                "request_id": body.request_id,
            },
        )
        await self._append_event(
            task.id,
            "task/control",
            {
                "action": body.action,
                "request_id": body.request_id,
                "input_id": str(input_row.id),
                "run_id": result.get("run_id"),
            },
        )
        await self._refresh_stage(task, reason=f"control:{body.action}")
        await self.db.refresh(task)
        return await self._serialize_task(task, detail=True)

    # ── 通知 outbox ──────────────────────────────────────────────────
    async def list_notifications(
        self, user: User, *, status: str | None = None, limit: int = 100
    ) -> dict[str, Any]:
        limit = max(1, min(int(limit), 200))
        conds = [PaNotification.user_id == user.id]
        if status:
            conds.append(PaNotification.status == status)
        rows = (
            await self.db.execute(
                select(PaNotification)
                .where(*conds)
                .order_by(PaNotification.created_at.desc())
                .limit(limit)
            )
        ).scalars().all()
        return {"items": [serialize_notification(row) for row in rows], "total": len(rows)}

    async def withdraw_notification(self, user: User, notification_id: str) -> dict[str, Any]:
        nid = _uuid(notification_id, "通知")
        row = await self.db.get(PaNotification, nid)
        if row is None or row.user_id != user.id:
            raise HTTPException(status_code=404, detail="通知不存在")
        if row.status == "pending":
            row.status = "withdrawn"
            row.updated_at = _now()
            await self.db.commit()
        return serialize_notification(row)

    # ── Isla 工具/入口 ───────────────────────────────────────────────
    async def isla_propose_task(self, user: User, body: IslaProposeIn) -> dict[str, Any]:
        workspace = await self._resolve_workspace(user, {"project_id": body.project_id} if body.project_id else {})
        message = body.message.strip()
        title = (body.title or "").strip()
        if not title:
            first = next((line.strip() for line in message.splitlines() if line.strip()), "任务")
            title = " ".join(first.lstrip("#>*-+ ").split())[:60]
        spec = TaskSpecIn(
            title=title,
            goal=message,
            acceptance=["完成用户目标并回报结果", "说明验证方式与产出"],
            origin={"source": "isla", "message_excerpt": message[:200]},
            project_ref={"project_id": str(workspace.id), "workspace_mode": "existing"},
        )
        return {
            "spec": spec.model_dump(),
            "project": {
                "id": str(workspace.id),
                "name": workspace.name,
                "root_path": getattr(workspace, "root_path", "") or workspace.path,
            },
        }

    async def isla_memory_write(self, user: User, body: IslaMemoryIn) -> dict[str, Any]:
        if body.confirm is not True:
            raise HTTPException(status_code=422, detail="写入记忆需要用户确认 confirm=true")
        from src.personal.dto import PersonalLedgerIn  # noqa: PLC0415
        from src.personal.service import PersonalService  # noqa: PLC0415

        personal = PersonalService(self.db)
        tenant_id = await personal.tenant_id(user)
        actor = await personal.actor_name(user)
        row = await personal.append(
            tenant_id,
            PersonalLedgerIn(
                text=body.text.strip(),
                actor=actor,
                kind="note",
                source="isla",
                provenance={"isla_confirmed": True, "why": body.why.strip()},
            ),
        )
        self.db.add(
            PluginAudit(
                tenant_id=tenant_id,
                user_id=user.id,
                profile="pa-isla",
                action="memory_write",
                target=str(row.get("id", ""))[:255],
                status="ok",
                detail={"event_id": row.get("id"), "why": body.why.strip()[:200]},
            )
        )
        await self.db.commit()
        return {"ok": True, "event": row}

    async def isla_task_summary(self, user: User, task_id: str) -> dict[str, Any]:
        task = await self._load_task(user, task_id)
        latest = await self._latest_report(task.id)
        pending = await self._pending_attentions(task.id)
        evidence = (
            await self.db.execute(
                select(PaEvidence)
                .where(PaEvidence.task_id == task.id)
                .order_by(PaEvidence.created_at.desc())
                .limit(8)
            )
        ).scalars().all()
        return {
            "id": str(task.id),
            "title": task.title,
            "stage": task.stage,
            "summary": latest.summary if latest else "",
            "report_state": latest.state if latest else None,
            "evidence": [serialize_evidence(row) for row in evidence],
            "attention": [serialize_attention(row) for row in pending],
            "build_session_id": str(task.build_session_id) if task.build_session_id else None,
            "next_action": latest.next_action if latest else None,
        }


def get_pa_service(relation_db: AsyncSession) -> PaTaskService:
    return PaTaskService(relation_db)
