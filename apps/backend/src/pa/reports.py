"""PA reports 职责：由 PaTaskService facade 组合。"""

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


class ReportsMixin:
    async def _enqueue_memory_reflect(
        self,
        task: PaTask,
        *,
        report_id: str | None = None,
        attention_id: str | None = None,
        source_kind: str = "task_report",
    ) -> None:
        """Queue AAR-lite memory extraction; task facts stay in PA, never block or fake delete."""
        try:
            user = await self.db.get(User, task.user_id)
            if user is None:
                return
            from src.personal.worker import enqueue_task_reflect  # noqa: PLC0415

            await enqueue_task_reflect(
                self.db,
                user=user,
                task_id=str(task.id),
                report_id=report_id,
                attention_id=attention_id,
                source_kind=source_kind,
                source_id=report_id or attention_id or str(task.id),
                commit=True,
            )
        except Exception as exc:  # noqa: BLE001 memory extraction must not break task flow
            from src.middleware.logger import config_logger  # noqa: PLC0415

            config_logger.warning("task memory reflect enqueue failed: %s", type(exc).__name__)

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
        meta = dict(task.meta or {})
        meta.pop("awaiting_new_report", None)
        meta.pop("recovering", None)
        task.meta = meta
        if payload.state == "ready":
            await self._collect_auto_evidence(task)
        session_for_task = await self._session_for(task)
        if session_for_task is not None and session_for_task.status == "interrupted":
            session_for_task.status = "idle"
        if payload.state != "waiting":
            for item in await self._pending_attentions(task.id):
                if item.kind == "review":
                    await self.mark_attention_closed(
                        item.id,
                        status="cancelled",
                        response={"superseded_by": f"report:{payload.state}"},
                    )
        inputs = (
            await self.db.execute(
                select(PaTaskInput).where(
                    PaTaskInput.task_id == task.id,
                    PaTaskInput.status.in_(("delivered", "read")),
                )
            )
        ).scalars().all()
        for item in inputs:
            if item.read_at is None:
                item.read_at = _now()
        if run_id is None:
            latest_run = (
                await self.db.execute(
                    select(BuildRun)
                    .where(BuildRun.task_id == task.id)
                    .order_by(BuildRun.started_at.desc(), BuildRun.id.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if latest_run is None:
                session_ids = [
                    sid
                    for sid in (
                        getattr(task, "session_id", None),
                        task.build_session_id,
                    )
                    if sid is not None
                ]
                if session_ids:
                    latest_run = (
                        await self.db.execute(
                            select(BuildRun)
                            .where(BuildRun.session_id.in_(session_ids))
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
        if payload.state in ("ready", "failed", "blocked"):
            await self._enqueue_memory_reflect(
                task, report_id=str(row.id), source_kind="task_report"
            )
        return serialize_report(row)

    async def record_run_finished(
        self,
        session_id: UUID | str,
        run_id: UUID | str | None,
        *,
        status: str,
        error: str | None = None,
    ) -> dict[str, Any] | None:
        """一轮 Build 结束只记进度事件，不自动生成 ready 报告/不改完成态。

        完成必须由显式 `pa_task_report(state=ready)` 或用户 `control_task(done)`
        触发；普通长会话的每轮结束不应把任务推到 review_ready。
        """
        sid = _uuid(session_id, "构建会话")
        session = await self.db.get(BuildSession, sid)
        if session is None:
            return None
        task = await resolve_active_task(self.db, session)
        if task is None:
            return None
        rid = _uuid(run_id, "运行") if run_id else None
        summary = str((session.meta or {}).get("last_assistant") or "")[:400]
        await self._append_event(
            task.id,
            "task/run_finished",
            {
                "run_id": str(rid) if rid else None,
                "status": status,
                "error": (error or "")[:500] or None,
                "summary_excerpt": summary,
            },
        )
        await self._refresh_stage(task, reason=f"run_finished:{status}")
        return None

    async def _collect_auto_evidence(self, task: PaTask) -> int:
        """幂等收集与任务关联的 checkpoint/测试/产物证据（最多 30 条自动证据）。"""
        raw_ws = (
            getattr(task, "workspace_id", None)
            or (task.project_ref or {}).get("workspace_id")
            or (task.project_ref or {}).get("project_id")
        )
        try:
            workspace_uuid = UUID(str(raw_ws)) if raw_ws else None
        except (TypeError, ValueError):
            workspace_uuid = None
        if workspace_uuid is None:
            return 0
        session_ids = [
            sid
            for sid in (getattr(task, "session_id", None), task.build_session_id)
            if sid is not None
        ]
        existing = (
            await self.db.execute(
                select(PaEvidence).where(PaEvidence.task_id == task.id)
            )
        ).scalars().all()
        keys: set[str] = set()
        auto_count = 0
        for row in existing:
            meta = row.meta or {}
            if meta.get("auto"):
                auto_count += 1
            key = str(meta.get("auto_key") or "")
            if key:
                keys.add(key)
        if auto_count >= 30:
            return 0
        from .export import redact  # noqa: PLC0415
        from . import project_state as _ps  # noqa: PLC0415

        def clean_text(value: Any, limit: int = 500) -> str:
            text = " ".join(str(redact(value) or "").split())
            return text[:limit]

        new_rows: list[PaEvidence] = []

        def maybe_add(
            *,
            kind: str,
            ref: str | None,
            hash_value: str | None,
            summary: str,
            meta: dict[str, Any],
        ) -> None:
            nonlocal auto_count
            key = str(meta.get("auto_key") or "")
            if not key or key in keys:
                return
            if auto_count >= 30:
                return
            keys.add(key)
            auto_count += 1
            new_rows.append(
                PaEvidence(
                    task_id=task.id,
                    kind=kind[:32],
                    ref=(ref or "")[:1024] or None,
                    hash=(hash_value or "")[:64] or None,
                    summary=clean_text(summary, 500) or None,
                    meta={"auto": True, **meta},
                )
            )

        cp_conds = [
            PaProjectLog.workspace_id == workspace_uuid,
            PaProjectLog.kind == "checkpoint",
        ]
        if session_ids:
            cp_conds.append(PaProjectLog.session_id.in_(set(session_ids)))
        checkpoints = list(
            (
                await self.db.execute(
                    select(PaProjectLog)
                    .where(*cp_conds)
                    .order_by(PaProjectLog.id.desc())
                    .limit(20)
                )
            ).scalars().all()
        )
        changed_paths: set[str] = set()
        for cp in reversed(checkpoints):
            payload = cp.payload or {}
            for path in payload.get("changed_files") or []:
                if str(path).strip():
                    changed_paths.add(str(path).strip())
            maybe_add(
                kind="checkpoint",
                ref=f"project_log:{int(cp.id)}",
                hash_value=None,
                summary=cp.summary or "",
                meta={
                    "auto_key": f"cp:{int(cp.id)}",
                    "workspace_id": str(workspace_uuid),
                    "log_id": int(cp.id),
                    "session_id": str(cp.session_id) if cp.session_id else None,
                    "source": "project_checkpoint",
                },
            )
            tests = payload.get("tests") if isinstance(payload.get("tests"), list) else []
            for index, item in enumerate(tests[:10]):
                if not isinstance(item, dict):
                    continue
                command = str(item.get("command") or "").strip()
                if not command:
                    continue
                status = str(item.get("status") or "unknown")
                maybe_add(
                    kind="test",
                    ref=command[:1024],
                    hash_value=None,
                    summary=f"{command} · {status}",
                    meta={
                        "auto_key": f"test:{int(cp.id)}:{index}",
                        "workspace_id": str(workspace_uuid),
                        "log_id": int(cp.id),
                        "session_id": str(cp.session_id) if cp.session_id else None,
                        "command": command[:500],
                        "status": status[:32],
                        "source": "checkpoint_test",
                    },
                )
            artifacts = (
                payload.get("artifacts")
                if isinstance(payload.get("artifacts"), list)
                else []
            )
            for index, item in enumerate(artifacts[:10]):
                if not isinstance(item, dict):
                    continue
                path = str(item.get("path") or "").strip()
                if not path:
                    continue
                art_id = str(item.get("id") or "")
                maybe_add(
                    kind="artifact",
                    ref=path[:1024],
                    hash_value=str(item.get("sha256") or "")[:64] or None,
                    summary=f"{item.get('title') or path} · {item.get('size') or 0}B",
                    meta={
                        "auto_key": f"artifact:{art_id or path}:{int(cp.id)}:{index}",
                        "workspace_id": str(workspace_uuid),
                        "log_id": int(cp.id),
                        "session_id": str(cp.session_id) if cp.session_id else None,
                        "source": "checkpoint_artifact",
                    },
                )
        # 直接关联会话的 Build Artifact 表（即使还没有 checkpoint 也收口）
        if session_ids:
            artifacts_rows = (
                await self.db.execute(
                    select(Artifact)
                    .where(
                        Artifact.session_id.in_(set(session_ids)),
                        Artifact.deleted_at.is_(None),
                    )
                    .order_by(Artifact.created_at.desc())
                    .limit(20)
                )
            ).scalars().all()
            for art in reversed(list(artifacts_rows)):
                if changed_paths and str(art.path or "") not in changed_paths:
                    continue
                if not changed_paths:
                    continue
                maybe_add(
                    kind="artifact",
                    ref=str(art.path or "")[:1024],
                    hash_value=str(art.sha256 or "")[:64] or None,
                    summary=f"{art.title or art.path} · {art.size or 0}B",
                    meta={
                        "auto_key": f"artifact_row:{art.id}",
                        "workspace_id": str(workspace_uuid),
                        "session_id": str(art.session_id) if art.session_id else None,
                        "source": "build_artifact",
                    },
                )
        if not new_rows:
            return 0
        for row in new_rows:
            self.db.add(row)
        await self.db.commit()
        await self._append_event(
            task.id,
            "task/evidence_auto",
            {
                "count": len(new_rows),
                "kinds": sorted({row.kind for row in new_rows}),
            },
        )
        return len(new_rows)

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

    async def enqueue_effect(
        self,
        user: User,
        *,
        kind: str,
        dedupe_key: str,
        payload: dict[str, Any],
        task_id: UUID | None = None,
        max_attempts: int = 3,
    ) -> dict[str, Any]:
        existing = (
            await self.db.execute(
                select(PaEffect).where(PaEffect.dedupe_key == dedupe_key[:255])
            )
        ).scalar_one_or_none()
        if existing is not None:
            return serialize_effect(existing)
        row = PaEffect(
            user_id=user.id,
            task_id=task_id,
            kind=kind[:32],
            dedupe_key=dedupe_key[:255],
            payload=dict(payload or {}),
            status="pending",
            attempts=0,
            max_attempts=max(1, int(max_attempts)),
            available_at=_now(),
        )
        self.db.add(row)
        await self.db.commit()
        await self.db.refresh(row)
        return serialize_effect(row)

    async def claim_effect(
        self, user: User | None = None, *, now: datetime | None = None
    ) -> dict[str, Any] | None:
        moment = now or _now()
        stmt = (
            select(PaEffect)
            .where(
                PaEffect.status == "pending",
                PaEffect.available_at <= moment,
            )
            .order_by(PaEffect.created_at.asc(), PaEffect.id.asc())
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if user is not None:
            stmt = stmt.where(PaEffect.user_id == user.id)
        row = (await self.db.execute(stmt)).scalar_one_or_none()
        if row is None:
            return None
        row.status = "running"
        row.attempts += 1
        row.updated_at = _now()
        await self.db.commit()
        await self.db.refresh(row)
        return serialize_effect(row)

    async def complete_effect(self, effect_id: str) -> dict[str, Any]:
        eid = _uuid(effect_id, "effect")
        row = await self.db.get(PaEffect, eid)
        if row is None:
            raise HTTPException(status_code=404, detail="effect 不存在")
        row.status = "done"
        row.finished_at = _now()
        row.updated_at = _now()
        await self.db.commit()
        await self.db.refresh(row)
        return serialize_effect(row)

    async def fail_effect(
        self,
        effect_id: str,
        error: Exception | str,
        *,
        retryable: bool | None = None,
    ) -> dict[str, Any]:
        eid = _uuid(effect_id, "effect")
        row = await self.db.get(PaEffect, eid)
        if row is None:
            raise HTTPException(status_code=404, detail="effect 不存在")
        retry = is_retryable_error(error) if retryable is None else bool(retryable)
        row.last_error = str(error)[:2000]
        row.updated_at = _now()
        if retry and row.attempts < row.max_attempts:
            row.status = "pending"
            row.available_at = _now() + timedelta(
                seconds=effect_backoff_seconds(max(1, row.attempts))
            )
        else:
            row.status = "dead" if retry else "failed"
            row.finished_at = _now()
        await self.db.commit()
        await self.db.refresh(row)
        return serialize_effect(row)

    async def list_effects(
        self, user: User, *, status: str | None = None, limit: int = 100
    ) -> dict[str, Any]:
        conds = [PaEffect.user_id == user.id]
        if status:
            conds.append(PaEffect.status == status)
        rows = (
            await self.db.execute(
                select(PaEffect)
                .where(*conds)
                .order_by(PaEffect.created_at.desc())
                .limit(max(1, min(int(limit), 200)))
            )
        ).scalars().all()
        return {"items": [serialize_effect(row) for row in rows], "total": len(rows)}

    async def enqueue_task_input(
        self,
        user: User,
        task_id: str,
        *,
        text: str,
        kind: str = "message",
        request_id: str | None = None,
    ) -> dict[str, Any]:
        task = await self._load_task(user, task_id)
        if task.stage in TERMINAL_STAGES:
            raise HTTPException(status_code=409, detail="任务已结束，不能再追加输入")
        if request_id:
            existing = (
                await self.db.execute(
                    select(PaTaskInput).where(
                        PaTaskInput.task_id == task.id,
                        PaTaskInput.request_id == request_id,
                    )
                )
            ).scalar_one_or_none()
            if existing is not None:
                out = serialize_input(existing)
                out["idempotent"] = True
                return out
        input_row = PaTaskInput(
            task_id=task.id,
            request_id=request_id,
            kind=kind[:16],
            text=text,
            status="pending",
            meta={"queued": True},
        )
        self.db.add(input_row)
        await self.db.commit()
        await self.db.refresh(input_row)
        await self._append_event(
            task.id,
            "task/input_queued",
            {"input_id": str(input_row.id), "kind": input_row.kind, "text_len": len(text)},
        )
        await self.enqueue_effect(
            user,
            kind="task_input",
            dedupe_key=f"input:{input_row.id}",
            payload={"input_id": str(input_row.id), "task_id": str(task.id)},
            task_id=task.id,
        )
        out = serialize_input(input_row)
        out["effect_dedupe_key"] = f"input:{input_row.id}"
        return out

    async def process_effect(self, effect_id: str, supervisor: Any) -> dict[str, Any]:
        eid = _uuid(effect_id, "effect")
        row = await self.db.get(PaEffect, eid)
        if row is None:
            raise HTTPException(status_code=404, detail="effect 不存在")
        if row.status == "done":
            return {"processed": False, "effect": serialize_effect(row)}
        if row.status in ("dead", "failed"):
            return {"processed": False, "effect": serialize_effect(row)}
        if row.status == "pending":
            if row.available_at is not None and row.available_at > _now():
                return {"processed": False, "not_due": True, "effect": serialize_effect(row)}
            row.status = "running"
            row.attempts += 1
            row.updated_at = _now()
            await self.db.commit()
        if row.kind != "task_input":
            row.status = "done"
            row.finished_at = _now()
            await self.db.commit()
            await self.db.refresh(row)
            return {"processed": True, "effect": serialize_effect(row)}
        input_id = (row.payload or {}).get("input_id")
        task_id = (row.payload or {}).get("task_id") or (str(row.task_id) if row.task_id else None)
        if not input_id or not task_id:
            out = await self.fail_effect(row.id, "task_input effect 缺少 input_id/task_id", retryable=False)
            return {"processed": False, "effect": out}
        input_row = await self.db.get(PaTaskInput, _uuid(input_id, "输入"))
        task = await self.db.get(PaTask, _uuid(task_id, "任务"))
        if input_row is None or task is None:
            out = await self.fail_effect(row.id, "输入或任务不存在", retryable=False)
            return {"processed": False, "effect": out}
        session = await self._session_for(task)
        if session is None:
            out = await self.fail_effect(row.id, "任务没有关联构建会话", retryable=False)
            return {"processed": False, "effect": out}
        # blocked/failed/needs_you 是等待人 hold：自动输入暂停，等显式控制解除。
        if task.stage in ("blocked", "failed", "needs_you"):
            row.status = "pending"
            row.available_at = _now()
            row.last_error = f"held: task stage {task.stage}"
            row.updated_at = _now()
            await self.db.commit()
            await self.db.refresh(row)
            return {"processed": False, "held": True, "effect": serialize_effect(row)}
        user = await self.db.get(User, row.user_id)
        if user is None:
            out = await self.fail_effect(row.id, "用户不存在", retryable=False)
            return {"processed": False, "effect": out}
        try:
            result = await supervisor.start_turn(
                user,
                str(session.id),
                input_row.text,
                None,
                mode="steer" if task.stage == "working" else "queue",
            )
        except Exception as exc:  # noqa: BLE001
            out = await self.fail_effect(row.id, exc)
            if out["status"] in ("dead", "failed"):
                input_row.status = "failed"
                input_row.finished_at = _now()
                await self.db.commit()
                await self._refresh_stage(task, reason="input_delivery_failed")
            return {"processed": False, "effect": out, "error": str(exc)}
        input_row.status = "delivered"
        input_row.delivered_at = _now()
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
        row.status = "done"
        row.finished_at = _now()
        row.updated_at = _now()
        await self.db.commit()
        await self._append_event(
            task.id,
            "task/input_delivered",
            {"input_id": str(input_row.id), "run_id": result.get("run_id")},
        )
        await self._refresh_stage(task, reason="effect_delivered")
        await self.db.refresh(row)
        return {"processed": True, "effect": serialize_effect(row)}

    async def health(self, user: User) -> dict[str, Any]:
        now = _now()
        items: list[dict[str, Any]] = []

        # worker：build 模型绑定 + dsh runtime（setup / error 可行动）
        try:
            bound = bool(inference_bindings.current_spec("build"))
        except Exception:  # noqa: BLE001
            bound = False
        runtime_exists = lock.runtime_bin().exists()
        if not bound:
            items.append({
                "key": "worker",
                "status": "error",
                "detail": "Build 专用模型尚未绑定",
                "fix": "到管理台「模型推理」手动绑定 build 角色",
                "actionable": "need_setup",
            })
        elif not runtime_exists:
            items.append({
                "key": "worker",
                "status": "error",
                "detail": f"dsh runtime 不存在：{lock.runtime_bin()}",
                "fix": "运行 scripts/install_dsh.py 安装锁定版本",
                "actionable": "restart_fix",
            })
        else:
            active = await self._active_slot_count(user.id)
            items.append({
                "key": "worker",
                "status": "ready",
                "detail": f"worker 槽位 {active}/{worker_slots()}",
                "fix": "",
                "actionable": "",
            })

        # task：单次失败只是提醒；多项持续失败才报 error
        rows = (
            await self.db.execute(
                select(PaTask.stage, func.count()).where(PaTask.user_id == user.id).group_by(PaTask.stage)
            )
        ).all()
        counts = {stage: int(count) for stage, count in rows}
        failed = counts.get("failed", 0)
        interrupted = counts.get("interrupted", 0)
        queued = counts.get("queued", 0)
        if failed >= 3 or interrupted >= 3:
            items.append({
                "key": "task",
                "status": "error",
                "detail": f"{failed} 个失败 / {interrupted} 个中断任务",
                "fix": "到 Amy 或 Build 工作台查看失败任务并重试/取消",
                "actionable": "need_human",
            })
        elif failed or interrupted or queued:
            items.append({
                "key": "task",
                "status": "warning",
                "detail": f"失败 {failed} · 中断 {interrupted} · 排队 {queued}",
                "fix": "单次失败不视为服务错误；可在任务卡重试或继续",
                "actionable": "need_human",
            })
        else:
            items.append({"key": "task", "status": "ready", "detail": "没有失败/中断任务", "fix": "", "actionable": ""})

        # effect：dead 才是 error；重试中的 pending 只是 warning
        effect_rows = (
            await self.db.execute(
                select(PaEffect.status, func.count()).where(PaEffect.user_id == user.id).group_by(PaEffect.status)
            )
        ).all()
        ecounts = {status: int(count) for status, count in effect_rows}
        dead = ecounts.get("dead", 0) + ecounts.get("failed", 0)
        retrying = int(
            (
                await self.db.execute(
                    select(func.count())
                    .select_from(PaEffect)
                    .where(
                        PaEffect.user_id == user.id,
                        PaEffect.status == "pending",
                        PaEffect.attempts > 0,
                    )
                )
            ).scalar_one()
            or 0
        )
        if dead:
            items.append({
                "key": "effect",
                "status": "error",
                "detail": f"{dead} 个 effect 已终止失败",
                "fix": "查看 /api/pa/effects 的 last_error 后用任务重试或重新派发",
                "actionable": "restart_fix",
            })
        elif retrying:
            items.append({
                "key": "effect",
                "status": "warning",
                "detail": f"{retrying} 个 effect 等待退避重试",
                "fix": "瞬态错误会自动重试，最多 3 次",
                "actionable": "",
            })
        else:
            items.append({"key": "effect", "status": "ready", "detail": "outbox 干净", "fix": "", "actionable": ""})

        # attention：过期未处理才是 error；pending 是正常待办
        overdue = int(
            (
                await self.db.execute(
                    select(func.count())
                    .select_from(PaAttention)
                    .where(
                        PaAttention.user_id == user.id,
                        PaAttention.status == "pending",
                        PaAttention.expires_at.is_not(None),
                        PaAttention.expires_at < now,
                    )
                )
            ).scalar_one()
            or 0
        )
        pending_count = int(
            (
                await self.db.execute(
                    select(func.count())
                    .select_from(PaAttention)
                    .where(
                        PaAttention.user_id == user.id,
                        PaAttention.status == "pending",
                    )
                )
            ).scalar_one()
            or 0
        )
        if overdue:
            items.append({
                "key": "attention",
                "status": "error",
                "detail": f"{overdue} 条注意力已过期未处理",
                "fix": "到 Amy「待你处理」重新发起或取消对应任务",
                "actionable": "need_human",
            })
        elif pending_count:
            items.append({
                "key": "attention",
                "status": "ready",
                "detail": f"{pending_count} 条待你处理",
                "fix": "",
                "actionable": "",
            })
        else:
            items.append({"key": "attention", "status": "ready", "detail": "没有待你处理", "fix": "", "actionable": ""})

        # source：M4 接入前明确是 setup，不是 error
        source_rows = 0
        try:
            from src.models import PaSource  # noqa: PLC0415

            source_rows = int(
                (await self.db.execute(select(func.count()).select_from(PaSource))).scalar_one() or 0
            )
            source_error = int(
                (
                    await self.db.execute(
                        select(func.count())
                        .select_from(PaSource)
                        .where(PaSource.status == "error")
                    )
                ).scalar_one()
                or 0
            )
        except Exception:  # noqa: BLE001 表在 M4 迁移前不存在
            source_rows = 0
            source_error = 0
        if source_error:
            items.append({
                "key": "source",
                "status": "error",
                "detail": f"{source_error} 个主动来源异常",
                "fix": "检查 Source 游标与健康详情后重启该来源",
                "actionable": "restart_fix",
            })
        elif source_rows == 0:
            items.append({
                "key": "source",
                "status": "setup",
                "detail": "尚未配置主动信息来源",
                "fix": "在 PA 主动入口添加本地定时/文件 Source",
                "actionable": "need_setup",
            })
        else:
            items.append({"key": "source", "status": "ready", "detail": f"{source_rows} 个来源", "fix": "", "actionable": ""})

        bad = [item for item in items if item["status"] in ("error", "warning", "setup")]
        overall = "error" if any(item["status"] == "error" for item in items) else (
            "degraded" if bad else "ok"
        )
        return {"status": overall, "items": items, "generated_at": _iso(now)}

    async def export_task(self, user: User, task_id: str) -> str:
        task = await self._load_task(user, task_id)
        reports = (
            await self.db.execute(
                select(PaTaskReport)
                .where(PaTaskReport.task_id == task.id)
                .order_by(PaTaskReport.created_at.asc(), PaTaskReport.id.asc())
            )
        ).scalars().all()
        evidence = (
            await self.db.execute(
                select(PaEvidence)
                .where(PaEvidence.task_id == task.id)
                .order_by(PaEvidence.created_at.asc(), PaEvidence.id.asc())
            )
        ).scalars().all()
        attentions = (
            await self.db.execute(
                select(PaAttention)
                .where(PaAttention.task_id == task.id)
                .order_by(PaAttention.created_at.asc(), PaAttention.id.asc())
            )
        ).scalars().all()
        lines: list[dict[str, Any]] = []
        spec = {
            "id": str(task.id),
            "title": task.title,
            "goal": task.goal,
            "acceptance": task.acceptance or [],
            "origin": task.origin or {},
            "project_ref": task.project_ref or {},
            "context_refs": [
                {
                    key: value
                    for key, value in (ref or {}).items()
                    if key in ("type", "label", "source_hash", "resolved_at", "truncated", "document_id", "artifact_id", "session_id", "url", "name", "root_id", "path")
                }
                for ref in (task.context_refs or [])
            ],
            "capability_profile": task.capability_profile,
            "model_binding": task.model_binding,
            "network": getattr(task, "network", None),
            "budget": task.budget or {},
            "approval_policy": task.approval_policy,
            "proactive": task.proactive,
            "prompt_revision": (task.meta or {}).get("prompt_revision"),
            "created_at": _iso(task.created_at),
            "updated_at": _iso(task.updated_at),
            "ended_at": _iso(task.ended_at),
        }
        lines.append({"type": "task", "spec": redact(spec)})
        for ref in spec["context_refs"]:
            lines.append({"type": "context_ref", "ref": redact(ref)})
        for row in reports:
            report = serialize_report(row)
            lines.append({
                "type": "report",
                "report": redact({
                    "state": report["state"],
                    "summary": report["summary"],
                    "evidence": report["evidence"],
                    "usage": report["usage"],
                    "next_action": report["next_action"],
                    "source": report["source"],
                    "created_at": report["created_at"],
                }),
            })
        for row in evidence:
            ev = serialize_evidence(row)
            lines.append({
                "type": "evidence",
                "evidence": redact({
                    "kind": ev["kind"],
                    "ref": ev["ref"],
                    "hash": ev["hash"],
                    "summary": ev["summary"],
                    "meta": ev["meta"],
                    "created_at": ev["created_at"],
                }),
            })
        for row in attentions:
            att = serialize_attention(row)
            lines.append({
                "type": "attention",
                "attention": redact({
                    "kind": att["kind"],
                    "human_action": att["human_action"],
                    "status": att["status"],
                    "options": att["options"],
                    "response": att["response"],
                    "created_at": att["created_at"],
                    "answered_at": att["answered_at"],
                }),
            })
        feedback = (task.meta or {}).get("feedback")
        if feedback:
            lines.append({"type": "feedback", "feedback": redact(feedback)})
        lines.append({
            "type": "summary",
            "reports": len(reports),
            "evidence": len(evidence),
            "attentions": len(attentions),
            "has_context_text": bool(task.context_text),
        })
        return "\n".join(json.dumps(line, ensure_ascii=False) for line in lines) + "\n"

    async def _active_prompt(self, scope: str = "default") -> PaPromptVersion | None:
        return (
            await self.db.execute(
                select(PaPromptVersion)
                .where(PaPromptVersion.scope == scope, PaPromptVersion.is_default.is_(True))
                .order_by(PaPromptVersion.version.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

    async def _prompt_latest(self, scope: str) -> PaPromptVersion | None:
        return (
            await self.db.execute(
                select(PaPromptVersion)
                .where(PaPromptVersion.scope == scope)
                .order_by(PaPromptVersion.version.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

    async def list_prompts(self, user: User, scope: str = "default") -> dict[str, Any]:
        rows = (
            await self.db.execute(
                select(PaPromptVersion)
                .where(PaPromptVersion.scope == scope)
                .order_by(PaPromptVersion.version.desc())
            )
        ).scalars().all()
        active = next((row for row in rows if row.is_default), None)
        return {
            "scope": scope,
            "latest_version": rows[0].version if rows else 0,
            "default_version": active.version if active else None,
            "items": [serialize_prompt_version(row) for row in rows],
        }

    async def _create_prompt_row(
        self,
        user: User,
        *,
        scope: str,
        content: Any,
        note: str,
        base_revision: int | None,
        make_default: bool,
    ) -> PaPromptVersion:
        text = render_prompt_content(content)
        if not text:
            raise HTTPException(status_code=422, detail="提示词内容不能为空")
        latest = await self._prompt_latest(scope)
        latest_version = latest.version if latest else 0
        if base_revision is not None and int(base_revision) != latest_version:
            raise HTTPException(
                status_code=409,
                detail=f"提示词版本冲突：当前最新版本 {latest_version}，提交基线 {base_revision}",
            )
        if latest is not None and render_prompt_content(latest.content) == text and latest.is_default == make_default:
            raise HTTPException(status_code=409, detail="提示词内容与最新版本相同")
        if make_default:
            previous = (
                await self.db.execute(
                    select(PaPromptVersion).where(
                        PaPromptVersion.scope == scope,
                        PaPromptVersion.is_default.is_(True),
                    )
                )
            ).scalars().all()
            for row in previous:
                row.is_default = False
        row = PaPromptVersion(
            scope=scope,
            version=latest_version + 1,
            base_revision=base_revision,
            content={"text": text} if isinstance(content, str) else content,
            note=note,
            is_default=make_default,
            created_by=user.id,
        )
        self.db.add(row)
        await self.db.commit()
        await self.db.refresh(row)
        self.db.add(
            PluginAudit(
                tenant_id=user.tenant_id,
                user_id=user.id,
                profile="pa-prompt",
                action="prompt_version",
                target=f"{scope}@v{row.version}",
                status="ok",
                detail={"scope": scope, "version": row.version, "base_revision": base_revision, "note": note},
            )
        )
        await self.db.commit()
        return row

    async def create_prompt_version(
        self, user: User, body: PromptVersionIn
    ) -> dict[str, Any]:
        scope = (body.scope or "default").strip()[:120]
        row = await self._create_prompt_row(
            user,
            scope=scope,
            content=body.content,
            note=body.note,
            base_revision=body.base_revision,
            make_default=body.make_default,
        )
        return serialize_prompt_version(row)

    async def preview_prompt(self, user: User, body: PromptPreviewIn) -> dict[str, Any]:
        scope = (body.scope or "default").strip()[:120]
        active = await self._active_prompt(scope)
        default_text = render_prompt_content(active.content) if active else ""
        if body.content is not None:
            text = render_prompt_content(body.content)
            version = None
        elif body.version is not None:
            row = (
                await self.db.execute(
                    select(PaPromptVersion).where(
                        PaPromptVersion.scope == scope,
                        PaPromptVersion.version == int(body.version),
                    )
                )
            ).scalar_one_or_none()
            if row is None:
                raise HTTPException(status_code=404, detail="提示词版本不存在")
            text = render_prompt_content(row.content)
            version = row.version
        else:
            text = default_text
            version = active.version if active else None
        diff = "\n".join(
            difflib.unified_diff(
                default_text.splitlines(),
                text.splitlines(),
                fromfile="default",
                tofile="preview",
                lineterm="",
            )
        )
        return {
            "scope": scope,
            "version": version,
            "text": text,
            "default_version": active.version if active else None,
            "default_text": default_text,
            "diff": diff,
            "same_as_default": text == default_text,
        }

    async def rollback_prompt(
        self, user: User, body: PromptRollbackIn
    ) -> dict[str, Any]:
        scope = (body.scope or "default").strip()[:120]
        target = (
            await self.db.execute(
                select(PaPromptVersion).where(
                    PaPromptVersion.scope == scope,
                    PaPromptVersion.version == int(body.version),
                )
            )
        ).scalar_one_or_none()
        if target is None:
            raise HTTPException(status_code=404, detail="提示词版本不存在")
        latest = await self._prompt_latest(scope)
        row = PaPromptVersion(
            scope=scope,
            version=(latest.version if latest else 0) + 1,
            base_revision=latest.version if latest else 0,
            content=target.content,
            note=(body.note or f"rollback to v{target.version}")[:200],
            is_default=True,
            created_by=user.id,
        )
        previous = (
            await self.db.execute(
                select(PaPromptVersion).where(
                    PaPromptVersion.scope == scope,
                    PaPromptVersion.is_default.is_(True),
                )
            )
        ).scalars().all()
        for old in previous:
            old.is_default = False
        self.db.add(row)
        await self.db.commit()
        await self.db.refresh(row)
        self.db.add(
            PluginAudit(
                tenant_id=user.tenant_id,
                user_id=user.id,
                profile="pa-prompt",
                action="prompt_rollback",
                target=f"{scope}@v{row.version}",
                status="ok",
                detail={"rolled_back_to": target.version, "new_version": row.version},
            )
        )
        await self.db.commit()
        return serialize_prompt_version(row)

    async def diff_prompt(
        self, user: User, scope: str, from_version: int, to_version: int
    ) -> dict[str, Any]:
        rows = (
            await self.db.execute(
                select(PaPromptVersion).where(
                    PaPromptVersion.scope == scope,
                    PaPromptVersion.version.in_((int(from_version), int(to_version))),
                )
            )
        ).scalars().all()
        by_version = {row.version: row for row in rows}
        if int(from_version) not in by_version or int(to_version) not in by_version:
            raise HTTPException(status_code=404, detail="提示词版本不存在")
        a = render_prompt_content(by_version[int(from_version)].content)
        b = render_prompt_content(by_version[int(to_version)].content)
        diff = "\n".join(
            difflib.unified_diff(
                a.splitlines(),
                b.splitlines(),
                fromfile=f"v{from_version}",
                tofile=f"v{to_version}",
                lineterm="",
            )
        )
        return {"scope": scope, "from": int(from_version), "to": int(to_version), "diff": diff}

    async def amy_memory_write(self, user: User, body: AmyMemoryIn) -> dict[str, Any]:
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
                source="amy",
                provenance={"amy_confirmed": True, "why": body.why.strip()},
            ),
        )
        self.db.add(
            PluginAudit(
                tenant_id=tenant_id,
                user_id=user.id,
                profile="pa-amy",
                action="memory_write",
                target=str(row.get("id", ""))[:255],
                status="ok",
                detail={"event_id": row.get("id"), "why": body.why.strip()[:200]},
            )
        )
        await self.db.commit()
        return {"ok": True, "event": row}
