"""PA dispatch 职责：由 PaTaskService facade 组合。"""

from __future__ import annotations

import difflib
import functools
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional
from uuid import UUID, uuid4

import anyio
from fastapi import HTTPException
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.build import lock
from src.build import projects as build_projects
from src.build import workspace_access
from src.inference import bindings as inference_bindings
from src.models import (
    Artifact,
    BuildEvent,
    BuildRun,
    BuildSession,
    BuildWorkspace,
    PaAttention,
    PaEffect,
    PaEvidence,
    PaNotification,
    PaProjectLog,
    PaPromptVersion,
    PaTask,
    PaTaskEvent,
    PaTaskInput,
    PaTaskReport,
    PluginAudit,
    User,
)
from src.user.auth.service import is_admin
from src.user.preferences import apply_memory_preferences_to_prompt

from . import project_state, worktree
from .delivery import contract_prompt_lines, resolve_contract, run_preflight
from .templates import sanitize_snapshot, snapshot_for_dispatch
from .export import parse_export_records, redact, replay_summary
from .dto import (
    AttentionRespondIn,
    AttentionToolIn,
    ContextReadIn,
    EvidenceIn,
    AmyMemoryIn,
    AmyProposeIn,
    PromptPreviewIn,
    PromptRollbackIn,
    PromptVersionIn,
    TaskControlIn,
    TaskNetworkIn,
    TaskReportIn,
    TaskSpecIn,
)

from .common import (
    TERMINAL_STAGES,
    DEFAULT_TASK_ACCEPTANCE,
    DEFAULT_PA_WORKER_SLOTS,
    DEFAULT_EFFECT_BACKOFF_SECONDS,
    RETRYABLE_HTTP,
    _now,
    _iso,
    resolve_active_task,
    _env_int,
    worker_slots,
    effect_backoff_seconds,
    is_retryable_error,
    _uuid,
    _clean_lines,
    _normalize_task_network,
    _task_prompt,
    render_prompt_content,
    serialize_prompt_version,
    serialize_task_event,
    serialize_input,
    serialize_report,
    serialize_attention,
    serialize_evidence,
    serialize_effect,
    serialize_notification,
)


class DispatchMixin:
    async def primary_session_for(
        self, workspace: BuildWorkspace, user: User
    ) -> BuildSession | None:
        """只返回查看者自己的、非隐藏、非 creator、未归档的会话。"""
        from src.build.session_scope import is_hidden_session, not_hidden_session_clause

        viewer_id = int(user.id)

        def _visible(session: BuildSession | None) -> bool:
            return (
                session is not None
                and session.workspace_id == workspace.id
                and int(session.user_id) == viewer_id
                and getattr(session, "kind", "build") != "creator"
                and not bool(getattr(session, "archived", False))
                and not is_hidden_session(session)
            )

        primary_raw = (workspace.meta or {}).get("pa_primary_session_id")
        if primary_raw:
            try:
                sid = UUID(str(primary_raw))
            except ValueError:
                sid = None
            if sid is not None:
                session = await self.db.get(BuildSession, sid)
                if _visible(session):
                    return session
        return (
            await self.db.execute(
                select(BuildSession)
                .where(
                    BuildSession.workspace_id == workspace.id,
                    BuildSession.user_id == viewer_id,
                    BuildSession.kind != "creator",
                    BuildSession.archived.is_(False),
                    not_hidden_session_clause(),
                )
                .order_by(BuildSession.updated_at.desc(), BuildSession.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

    async def _resolve_dispatch_session(
        self, user: User, workspace: BuildWorkspace, spec: TaskSpecIn
    ) -> BuildSession | None:
        raw_id = getattr(spec, "session_id", None)
        if raw_id:
            from src.build.session_scope import is_hidden_session  # noqa: PLC0415

            try:
                sid = UUID(str(raw_id))
            except ValueError as exc:
                raise HTTPException(status_code=404, detail="会话不存在") from exc
            session = await self.db.get(BuildSession, sid)
            if (
                session is None
                or session.user_id != user.id
                or session.workspace_id != workspace.id
                or getattr(session, "kind", "build") == "creator"
                or is_hidden_session(session)
            ):
                raise HTTPException(status_code=404, detail="会话不存在")
            return session
        return await self.primary_session_for(workspace, user)

    async def _resolve_workspace(self, user: User, project_ref: dict[str, Any]) -> BuildWorkspace:
        project_id = (project_ref or {}).get("project_id") or (project_ref or {}).get("workspace_id")
        if project_id:
            try:
                uid = UUID(str(project_id))
            except ValueError as exc:
                raise HTTPException(status_code=404, detail="项目不存在") from exc
            row = await self.db.get(BuildWorkspace, uid)
            if row is None:
                raise HTTPException(status_code=404, detail="项目不存在")
            if not await workspace_access.workspace_allowed(self.db, user, row, "read"):
                raise HTTPException(status_code=404, detail="项目不存在")
            if build_projects.is_archived_workspace(row):
                raise HTTPException(status_code=409, detail="项目已归档，请先恢复后再派发")
            if not await workspace_access.workspace_allowed(self.db, user, row, "write"):
                raise HTTPException(status_code=403, detail="只读工作区不能派发任务")
            return row
        row = await build_projects.resolve_default_project(self.db, user)
        if row is not None:
            return row
        from src.build.service import BuildService  # noqa: PLC0415

        return await BuildService(self.db).ensure_workspace(user)

    async def _prepare_task_workspace(
        self,
        user: User,
        task: PaTask,
        base: BuildWorkspace,
        project_ref: dict[str, Any],
    ) -> BuildWorkspace | None:
        """为任务准备 worktree + 一次性 prepare；失败返回 None 并把任务标 failed。"""
        mode = task.meta.get("workspace_mode") or "existing"
        base_root = Path(getattr(base, "root_path", "") or base.path).expanduser().resolve()
        task_workspace = base
        try:
            if mode == "worktree":
                base_ref = str(project_ref.get("base_ref") or "HEAD")
                short = str(task.id).replace("-", "")[:8]
                template = (base.meta or {}).get("worktree_root") or project_ref.get("worktree_root")
                if template:
                    target_text = str(template).format(
                        project=base.slug or "project",
                        task_id=str(task.id),
                        short=short,
                    )
                    if "{short}" not in str(template) and "{task_id}" not in str(template):
                        target_text = str(Path(target_text) / short)
                    target = Path(target_text).expanduser().resolve(strict=False)
                else:
                    target = worktree.worktree_dir_for(base_root, base.slug, str(task.id))
                info = await anyio.to_thread.run_sync(
                    worktree.create_worktree, base_root, target, base_ref
                )
                row = BuildWorkspace(
                    user_id=user.id,
                    tenant_id=user.tenant_id,
                    name=f"{base.name} · {task.title[:20]}",
                    path=str(target),
                    root_path=str(target),
                    slug=f"wt-{short}-{base.slug or 'project'}"[:120],
                    kind="worktree",
                    parent_workspace_id=base.id,
                    capabilities=dict(base.capabilities or {}),
                    meta={
                        "managed": True,
                        "worktree_of": str(base.id),
                        "pa_task_id": str(task.id),
                        "parent_slug": base.slug or "project",
                    },
                )
                self.db.add(row)
                await self.db.commit()
                await self.db.refresh(row)
                task_workspace = row
                task.meta = {**(task.meta or {}), "worktree_path": str(target)}
                task.project_ref = {
                    **project_ref,
                    "workspace_id": str(row.id),
                    "worktree_path": str(target),
                    "base_ref": base_ref,
                }
                await self.db.commit()
                await self._append_event(
                    task.id,
                    "task/worktree",
                    {
                        "worktree_path": str(target),
                        "base_ref": base_ref,
                        "base_root": str(base_root),
                        "workspace_id": str(row.id),
                        "toplevel": info.get("toplevel"),
                    },
                )
            command = (
                (base.meta or {}).get("prepare_command")
                or project_ref.get("prepare_command")
            )
            prepare_timeout = float(
                (base.meta or {}).get("prepare_timeout")
                or project_ref.get("prepare_timeout")
                or 120
            )
            task_dir = Path(
                getattr(task_workspace, "root_path", "") or task_workspace.path
            ).resolve()
            env = worktree.task_env(
                task_id=str(task.id),
                task_title=task.title,
                project_id=str(base.id),
                project_name=base.name,
                task_dir=task_dir,
                repo_root=base_root,
                workspace_mode=mode,
                base_ref=str(project_ref.get("base_ref") or "HEAD"),
                user_id=user.id,
            )
            result = await anyio.to_thread.run_sync(
                functools.partial(
                    worktree.run_prepare,
                    command,
                    cwd=task_dir,
                    env=env,
                    timeout=prepare_timeout,
                )
            )
            task.meta = {**(task.meta or {}), "prepare": result}
            task.project_ref = {
                **(task.project_ref or {}),
                "workspace_id": str(task_workspace.id),
            }
            await self.db.commit()
            if result.get("status") == "failed":
                raise worktree.PrepareError(
                    f"prepare 命令失败：{result.get('output', '')[-500:] or 'non-zero exit'}",
                    result,
                )
            if result.get("status") == "ok":
                await self._append_event(
                    task.id,
                    "task/prepare",
                    {"status": "ok", "exit_code": result.get("exit_code"), "duration_ms": result.get("duration_ms")},
                )
            return task_workspace
        except worktree.PrepareError as exc:
            task.meta = {
                **(task.meta or {}),
                "last_error": exc.message[:2000],
                "prepare_failed": True,
            }
            task.stage = "failed"
            await self.db.commit()
            await self._append_event(
                task.id,
                "task/error",
                {"phase": "prepare", "message": exc.message[:2000], "detail": exc.detail},
            )
            return None
        except Exception as exc:  # noqa: BLE001
            task.meta = {
                **(task.meta or {}),
                "last_error": str(exc)[:2000],
                "prepare_failed": True,
            }
            task.stage = "failed"
            await self.db.commit()
            await self._append_event(
                task.id,
                "task/error",
                {"phase": "workspace", "message": str(exc)[:2000]},
            )
            return None

    async def _active_slot_count(self, user_id: int) -> int:
        rows = (
            await self.db.execute(
                select(PaTask).where(
                    PaTask.user_id == user_id,
                    PaTask.stage.not_in(tuple(TERMINAL_STAGES)),
                )
            )
        ).scalars().all()
        count = 0
        for row in rows:
            meta = row.meta or {}
            if row.stage in ("working", "needs_you") or int(meta.get("running_jobs") or 0) > 0:
                count += 1
        return count

    async def drain_queued_tasks(self, user: User, *, supervisor: Any = None) -> list[str]:
        """槽位空出后按 FIFO 启动排队任务；单次失败不重试，只标失败。"""
        if supervisor is None:
            from src.build.dsh import get_supervisor  # noqa: PLC0415

            supervisor = get_supervisor()
        started: list[str] = []
        limit = worker_slots()
        guard = 0
        while guard < 50:
            guard += 1
            active = await self._active_slot_count(user.id)
            if active >= limit:
                break
            queued = (
                await self.db.execute(
                    select(PaTask)
                    .where(
                        PaTask.user_id == user.id,
                        PaTask.stage == "queued",
                        PaTask.meta["queued_for_slot"].astext == "true",
                    )
                    .order_by(PaTask.created_at.asc(), PaTask.id.asc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if queued is None:
                break
            await self.start_task(user, str(queued.id), supervisor=supervisor)
            started.append(str(queued.id))
        return started

    async def _create_task(
        self,
        user: User,
        spec: TaskSpecIn,
        *,
        start: bool = True,
        supervisor: Any = None,
    ) -> PaTask:
        template_snapshot = None
        if getattr(spec, "template_id", None):
            template_snapshot = await snapshot_for_dispatch(self.db, user, spec.template_id)
        elif getattr(spec, "template", None):
            template_snapshot = sanitize_snapshot(spec.template)
        deliverable_preset = spec.deliverable_preset
        if deliverable_preset is None and template_snapshot:
            deliverable_preset = template_snapshot.get("deliverable_preset")
        delivery_contract = resolve_contract(deliverable_preset)
        network = _normalize_task_network(spec.network)
        workspace = await self._resolve_workspace(user, spec.project_ref)
        context_refs: list[dict[str, Any]] = []
        context_text = ""
        context_truncated = False
        from src.context_taint import summarize_taint  # noqa: PLC0415

        context_taint = summarize_taint([])
        if spec.context_refs:
            from src.build.context import ContextResolver  # noqa: PLC0415

            resolved = await ContextResolver(self.db).resolve(user, spec.context_refs)
            context_refs = resolved["refs"]
            context_text = resolved["text"]
            context_truncated = bool(resolved.get("truncated"))
            if isinstance(resolved.get("taint"), dict):
                context_taint = resolved["taint"]
        memory_snapshot: list[dict[str, Any]] = []
        personal_refs = [
            ref for ref in context_refs
            if ref.get("type") == "personal_quote"
        ]
        if personal_refs:
            from src.personal.service import PersonalService  # noqa: PLC0415

            personal = PersonalService(self.db)
            personal_tenant = await personal.tenant_id(user)
            for ref in personal_refs:
                row = await personal.by_id(
                    personal_tenant, str(ref.get("event_id") or "")
                )
                if row is None:
                    continue
                text = " ".join(str(row.get("text") or "").split())
                memory_snapshot.append({
                    "event_id": row.get("id"),
                    "excerpt": text[:160],
                    "hash": ref.get("source_hash") or row.get("hash"),
                    "kind": row.get("kind") or "",
                    "actor": row.get("actor") or "",
                    "date": str(row.get("occurred_at") or "")[:10],
                })
        memory_item_refs = [
            ref for ref in context_refs
            if ref.get("type") == "memory_item"
        ]
        if memory_item_refs:
            from src.models import PersonalMemoryItem  # noqa: PLC0415

            for ref in memory_item_refs:
                row = await self.db.get(
                    PersonalMemoryItem, str(ref.get("memory_id") or "")
                )
                if row is None:
                    continue
                text = " ".join(str(row.text or "").split())
                observed = row.observed_at or row.valid_from or row.created_at
                memory_snapshot.append({
                    "event_id": row.id,
                    "memory_id": row.id,
                    "excerpt": text[:160],
                    "hash": ref.get("source_hash") or row.content_hash,
                    "kind": row.memory_type,
                    "actor": row.origin or "",
                    "date": str(observed or "")[:10],
                })
        dispatch_mode = str(getattr(spec, "dispatch_mode", "auto") or "auto")
        if (
            dispatch_mode == "auto"
            and template_snapshot
            and template_snapshot.get("default_dispatch_mode")
        ):
            dispatch_mode = str(template_snapshot["default_dispatch_mode"])
        legacy_workspace_mode = str((spec.project_ref or {}).get("workspace_mode") or "")
        if dispatch_mode == "auto" and legacy_workspace_mode == "worktree":
            dispatch_mode = "new_worktree"
        if dispatch_mode not in ("auto", "existing_session", "new_session", "new_worktree"):
            raise HTTPException(status_code=422, detail="dispatch_mode 不合法")
        target_session: BuildSession | None = None
        if dispatch_mode in ("auto", "existing_session"):
            target_session = await self._resolve_dispatch_session(user, workspace, spec)
            if target_session is not None:
                active_task = await self.active_task_for_session(target_session)
                if active_task is not None and active_task.stage not in TERMINAL_STAGES:
                    if dispatch_mode == "existing_session" or getattr(spec, "session_id", None):
                        raise HTTPException(
                            status_code=409,
                            detail="目标会话有进行中的工作项，请先完成或改用 new_session/new_worktree",
                        )
                    # auto：主会话已有活跃工作项时不抢占，回退到新建会话
                    target_session = None
            if target_session is None:
                if dispatch_mode == "existing_session":
                    raise HTTPException(status_code=422, detail="项目没有可继续的会话")
                dispatch_mode = "new_session"
        project_ref = {
            **dict(spec.project_ref or {}),
            "project_id": str(workspace.id),
            "workspace_id": str(workspace.id),
            "project_name": workspace.name,
            "root_path": getattr(workspace, "root_path", "") or workspace.path,
            "workspace_mode": "worktree" if dispatch_mode == "new_worktree" else "existing",
        }
        task = PaTask(
            user_id=user.id,
            tenant_id=user.tenant_id,
            title=(spec.title or "任务").strip()[:200],
            goal=spec.goal.strip(),
            acceptance=_clean_lines(spec.acceptance) or _clean_lines(
                (template_snapshot or {}).get("acceptance") or []
            ),
            origin=dict(spec.origin or {}),
            project_ref=project_ref,
            context_refs=context_refs,
            context_text=context_text,
            capability_profile=spec.capability_profile,
            model_binding=spec.model_binding,
            network=network,
            budget=dict(spec.budget or {}),
            approval_policy=spec.approval_policy,
            proactive=spec.proactive,
            stage="queued",
            workspace_id=workspace.id,
            session_id=target_session.id if target_session is not None else None,
            meta={
                "context_truncated": context_truncated,
                "context_taint": context_taint,
                "project_id": str(workspace.id),
                "workspace_id": str(workspace.id),
                "workspace_mode": project_ref["workspace_mode"],
                "dispatch_mode": dispatch_mode,
                "deliverable_contract": delivery_contract,
                "deliverable_preset": delivery_contract.get("preset") or "standard",
                "task_profile": spec.task_profile,
                **(
                    {"task_template": template_snapshot}
                    if template_snapshot
                    else {}
                ),
                **(
                    {"memory_snapshot": memory_snapshot}
                    if memory_snapshot else {}
                ),
            },
        )
        self.db.add(task)
        await self.db.commit()
        await self.db.refresh(task)
        try:
            from src.amy.task_link import link_task_to_amy_message  # noqa: PLC0415

            await link_task_to_amy_message(self.db, user, spec.origin, task.id)
        except Exception:  # noqa: BLE001 线程回写失败不能把已创建任务变成 500
            pass
        if network is not None:
            self.db.add(
                PluginAudit(
                    tenant_id=user.tenant_id,
                    user_id=user.id,
                    profile="pa",
                    action="task_network",
                    target=str(task.id),
                    status="ok",
                    detail={"network": network, "confirm": True},
                )
            )
        active_prompt = await self._active_prompt("default")
        prompt_extra = render_prompt_content(active_prompt.content) if active_prompt else ""
        task.meta = {
            **(task.meta or {}),
            "prompt_revision": active_prompt.version if active_prompt else None,
            "skill_roots": [str(p) for p in lock.skill_dirs()],
            "agents_files": [str(p) for p in lock.asset_agent_files()],
        }
        await self.db.commit()
        await self._append_event(
            task.id,
            "task/created",
            {
                "title": task.title,
                "goal": task.goal,
                "acceptance": task.acceptance,
                "project_ref": task.project_ref,
                "context_refs": task.context_refs,
                "context_taint": context_taint,
                "capability_profile": task.capability_profile,
                "model_binding": task.model_binding,
                "network": network,
                "approval_policy": task.approval_policy,
                "deliverable_contract": delivery_contract,
                "deliverable_preset": delivery_contract.get("preset") or "standard",
                "task_profile": spec.task_profile,
                **(
                    {"task_template": template_snapshot}
                    if template_snapshot
                    else {}
                ),
                "prompt_revision": active_prompt.version if active_prompt else None,
                "skill_roots": task.meta.get("skill_roots") or [],
                "agents_files": task.meta.get("agents_files") or [],
            },
        )
        task_workspace = await self._prepare_task_workspace(user, task, workspace, project_ref)
        if task_workspace is None:
            return task
        from src.build.service import BuildService  # noqa: PLC0415

        if target_session is not None:
            session = await self.db.get(BuildSession, target_session.id)
            if session is None:
                raise HTTPException(status_code=404, detail="目标会话不存在")
            session.task_id = task.id
            session.meta = {
                **(session.meta or {}),
                "task_id": str(task.id),
                "pa_task": True,
                "pa_active_task_id": str(task.id),
            }
            await self.db.commit()
        else:
            build = BuildService(self.db)
            session = await build.create_session(
                user,
                title=task.title,
                kind="build",
                workspace_id=str(task_workspace.id),
            )
            session.task_id = task.id
            session_meta = {
                **(session.meta or {}),
                "task_id": str(task.id),
                "pa_task": True,
                "pa_active_task_id": str(task.id),
            }
            session.meta = session_meta
            await self.db.commit()
        task.workspace_id = workspace.id
        task.session_id = session.id
        task.build_session_id = session.id
        prompt, memory_pref_meta = apply_memory_preferences_to_prompt(
            _task_prompt(task, prompt_extra), user
        )
        task.meta = {
            **(task.meta or {}),
            "initial_prompt": prompt,
            "memory_preferences": memory_pref_meta,
        }
        task.project_ref = {**(task.project_ref or {}), "workspace_id": str(task_workspace.id)}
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
        await project_state.append_project_log(
            self.db,
            workspace_id=workspace.id,
            user_id=user.id,
            tenant_id=getattr(user, "tenant_id", None),
            session_id=session.id,
            task_id=task.id,
            kind="work_item_event",
            status="applied",
            summary=f"工作项「{task.title}」创建（{dispatch_mode}）"[:4000],
            payload={
                "event": "created",
                "title": task.title,
                "dispatch_mode": dispatch_mode,
                "session_id": str(session.id),
            },
            source={
                "workspace_id": str(workspace.id),
                "session_id": str(session.id),
                "task_id": str(task.id),
            },
            actor="user",
            updated_by=user.id,
        )
        if start:
            active = await self._active_slot_count(user.id)
            if active >= worker_slots():
                task.meta = {**(task.meta or {}), "queued_for_slot": True}
                await self.db.commit()
                await self._append_event(
                    task.id,
                    "task/queued",
                    {
                        "reason": "worker_slots",
                        "active": active,
                        "limit": worker_slots(),
                    },
                )
                await self._refresh_stage(task, reason="queued_for_slot")
            else:
                await self.start_task(
                    user, str(task.id), supervisor=supervisor, input_id=input_row.id
                )
                await self.db.refresh(task)
        return task

    async def start_queued_task(
        self,
        user: User,
        task_id: str,
        *,
        supervisor: Any = None,
    ) -> dict[str, Any]:
        """主人显式启动 queued 任务；槽位满时记 queued_for_slot 等槽位释放后启动。"""
        task = await self._load_task(user, task_id, lock=True)
        if task.stage != "queued":
            raise HTTPException(
                status_code=409, detail=f"当前阶段 {task.stage} 不能启动"
            )
        if supervisor is None:
            from src.build.dsh import get_supervisor  # noqa: PLC0415

            supervisor = get_supervisor()
        active = await self._active_slot_count(user.id)
        if active >= worker_slots():
            already_queued = bool((task.meta or {}).get("queued_for_slot"))
            if not already_queued:
                task.meta = {**(task.meta or {}), "queued_for_slot": True}
                await self.db.commit()
                await self._append_event(
                    task.id,
                    "task/queued",
                    {
                        "reason": "worker_slots",
                        "active": active,
                        "limit": worker_slots(),
                    },
                )
            await self._refresh_stage(task, reason="queued_for_slot")
            await self.db.refresh(task)
            return await self._serialize_task(task, detail=True)
        pending_input = (
            await self.db.execute(
                select(PaTaskInput)
                .where(
                    PaTaskInput.task_id == task.id,
                    PaTaskInput.status == "pending",
                )
                .order_by(PaTaskInput.created_at.asc(), PaTaskInput.id.asc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if not task.build_session_id:
            raise HTTPException(status_code=409, detail="任务没有关联构建会话")
        if await self.db.get(BuildSession, task.build_session_id) is None:
            raise HTTPException(status_code=409, detail="任务关联的构建会话不存在")
        # 先提交 working 状态并释放 pa_task 行锁：supervisor.start_turn 会开新 DB 会话写
        # build_run/任务关联（FK 需要 pa_task 行锁），持锁等待会与自身形成死锁。
        task.stage = "working"
        task.updated_at = _now()
        await self.db.commit()
        return await self.start_task(
            user,
            str(task.id),
            supervisor=supervisor,
            input_id=pending_input.id if pending_input is not None else None,
        )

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
        prompt, memory_pref_meta = apply_memory_preferences_to_prompt(prompt, user)
        task.meta = {**(task.meta or {}), "memory_preferences": memory_pref_meta}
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
        meta = dict(task.meta or {})
        meta.pop("queued_for_slot", None)
        meta.pop("recovering", None)
        task.meta = {
            **meta,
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
