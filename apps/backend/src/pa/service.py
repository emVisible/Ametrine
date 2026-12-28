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

TERMINAL_STAGES = {"done", "cancelled"}
DEFAULT_TASK_ACCEPTANCE = ("完成用户目标并回报结果", "说明验证方式与产出")
DEFAULT_PA_WORKER_SLOTS = 2
DEFAULT_EFFECT_BACKOFF_SECONDS = 5
RETRYABLE_HTTP = {408, 425, 429, 500, 502, 503, 504}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


async def resolve_active_task(db: AsyncSession, session: BuildSession) -> Optional[PaTask]:
    """会话当前活跃工作项：优先 meta 指针，其次最新非终态任务；不返回已终态任务。"""
    raw = (session.meta or {}).get("pa_active_task_id")
    if raw:
        try:
            tid = UUID(str(raw))
        except (TypeError, ValueError):
            tid = None
        if tid is not None:
            task = await db.get(PaTask, tid)
            if (
                task is not None
                and task.user_id == session.user_id
                and (task.session_id == session.id or task.build_session_id == session.id)
                and task.stage not in TERMINAL_STAGES
            ):
                return task
    task = (
        await db.execute(
            select(PaTask)
            .where(
                or_(
                    PaTask.session_id == session.id,
                    PaTask.build_session_id == session.id,
                ),
                PaTask.stage.not_in(tuple(TERMINAL_STAGES)),
            )
            .order_by(PaTask.created_at.desc(), PaTask.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if task is not None and task.user_id == session.user_id:
        return task
    legacy_id = getattr(session, "task_id", None)
    if legacy_id is not None:
        task = await db.get(PaTask, legacy_id)
        if (
            task is not None
            and task.user_id == session.user_id
            and task.stage not in TERMINAL_STAGES
            and (
                task.session_id in (None, session.id)
                and task.build_session_id in (None, session.id)
            )
        ):
            return task
    return None


def _env_int(name: str, default: int, *, minimum: int = 1) -> int:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value >= minimum else default


def worker_slots() -> int:
    return _env_int("AMETRINE_PA_WORKER_SLOTS", DEFAULT_PA_WORKER_SLOTS)


def effect_backoff_seconds(attempts: int) -> int:
    base = _env_int("AMETRINE_PA_EFFECT_BACKOFF_SECONDS", DEFAULT_EFFECT_BACKOFF_SECONDS)
    return base * (2 ** max(0, attempts - 1))


def is_retryable_error(exc: Exception | str | int) -> bool:
    text = str(exc)
    status = getattr(exc, "status_code", None)
    if status in RETRYABLE_HTTP:
        return True
    for code in RETRYABLE_HTTP:
        if f" {code} " in f" {text} " or f"HTTP {code}" in text or f"status {code}" in text:
            return True
    return any(word in text.lower() for word in ("timeout", "temporarily", "rate limit", "unavailable"))


def _uuid(value: Any, label: str) -> UUID:
    try:
        return value if isinstance(value, UUID) else UUID(str(value))
    except (ValueError, AttributeError, TypeError) as exc:
        raise HTTPException(status_code=404, detail=f"{label}不存在") from exc


def _clean_lines(values: list[Any] | None) -> list[str]:
    return [str(item).strip() for item in (values or []) if str(item).strip()]


def _normalize_task_network(raw: TaskNetworkIn | None) -> dict[str, Any] | None:
    """兼容旧任务 payload 的字段校验；dsh 原生权限不再消费网络 allowlist。"""
    if raw is None:
        return None
    mode = raw.mode
    if mode not in ("off", "full", "allowlist"):
        raise HTTPException(status_code=422, detail="network.mode 只能是 off、full 或 allowlist")
    hosts = [str(item).strip() for item in (raw.hosts or []) if str(item).strip()]
    for host in hosts:
        if any(token in host for token in ("://", "/", " ", "@")):
            raise HTTPException(status_code=422, detail=f"network.hosts 主机不合法：{host}")
    if mode == "allowlist" and not hosts:
        raise HTTPException(
            status_code=422,
            detail="network.hosts 在 allowlist 模式下至少需要一个主机",
        )
    cleaned: list[str] = []
    for host in hosts:
        lowered = host.lower().rstrip(".")
        if lowered and lowered not in cleaned:
            cleaned.append(lowered)
    return {"mode": mode, "hosts": [] if mode in ("off", "full") else cleaned[:64]}


def _task_prompt(task: PaTask, extra_prompt: str = "") -> str:
    lines: list[str] = []
    if extra_prompt.strip():
        lines.extend(["系统提示补充：", extra_prompt.strip(), ""])
    lines += [f"PA 任务：{task.title}", f"目标：{task.goal}"]
    if task.acceptance:
        lines.append("验收标准：")
        lines.extend(f"- {item}" for item in task.acceptance)
    if task_meta_contract := (task.meta or {}).get("deliverable_contract"):
        contract_lines = contract_prompt_lines(task_meta_contract if isinstance(task_meta_contract, dict) else None)
        if contract_lines:
            lines.append("")
            lines.extend(contract_lines)
    if (task.meta or {}).get("task_profile") == "deep_research":
        lines.append(
            "任务模板：深度研究。请多来源检索、对比与事实核验，区分已证实/推断/未知，"
            "输出带来源链接或引用编号的结构化研究报告与可执行结论。"
        )
    lines.append(
        "完成后请通过 pa_task_report 提交结构化报告（state=ready/failed/blocked/waiting，"
        "附 summary/evidence）；需要用户决定时通过 pa_task_attention 创建注意力，"
        "有产物/验证证据时通过 pa_evidence_add 追加。"
    )
    return "\n".join(lines)


def render_prompt_content(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, str):
                if item.strip():
                    parts.append(item.strip())
            elif isinstance(item, dict):
                title = str(item.get("title") or item.get("name") or "").strip()
                text = str(item.get("text") or item.get("content") or "").strip()
                if title and text:
                    parts.append(f"## {title}\n{text}")
                elif text:
                    parts.append(text)
                elif title:
                    parts.append(f"## {title}")
        return "\n\n".join(parts).strip()
    if isinstance(content, dict):
        if "sections" in content and isinstance(content["sections"], list):
            return render_prompt_content(content["sections"])
        if "text" in content:
            return str(content["text"]).strip()
        parts = []
        for key, value in content.items():
            text = render_prompt_content(value) if isinstance(value, (dict, list)) else str(value).strip()
            if text:
                parts.append(f"## {key}\n{text}")
        return "\n\n".join(parts).strip()
    return str(content).strip()


def serialize_prompt_version(row: PaPromptVersion) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "scope": row.scope,
        "version": row.version,
        "base_revision": row.base_revision,
        "content": row.content,
        "text": render_prompt_content(row.content),
        "note": row.note,
        "is_default": bool(row.is_default),
        "created_by": row.created_by,
        "created_at": _iso(row.created_at),
    }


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
        "task_id": str(row.task_id) if row.task_id else None,
        "workspace_id": str(row.workspace_id) if getattr(row, "workspace_id", None) else None,
        "session_id": str(row.session_id) if getattr(row, "session_id", None) else None,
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


def serialize_effect(row: PaEffect) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "user_id": row.user_id,
        "task_id": str(row.task_id) if row.task_id else None,
        "kind": row.kind,
        "dedupe_key": row.dedupe_key,
        "payload": row.payload or {},
        "status": row.status,
        "attempts": row.attempts,
        "max_attempts": row.max_attempts,
        "available_at": _iso(row.available_at),
        "last_error": row.last_error,
        "created_at": _iso(row.created_at),
        "finished_at": _iso(row.finished_at),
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
        stmt = (
            select(PaTask)
            .where(PaTask.id == uid)
            .execution_options(populate_existing=True)
        )
        if lock:
            stmt = stmt.with_for_update()
        row = (await self.db.execute(stmt)).scalar_one_or_none()
        if row is None or row.user_id != user.id:
            raise HTTPException(status_code=404, detail="任务不存在")
        user_tid = getattr(user, "tenant_id", None)
        task_tid = getattr(row, "tenant_id", None)
        if user_tid is not None and task_tid is not None and int(task_tid) != int(user_tid):
            raise HTTPException(status_code=404, detail="任务不存在")
        return row

    async def _session_for(self, task: PaTask) -> BuildSession | None:
        sid = getattr(task, "session_id", None) or task.build_session_id
        if not sid:
            return None
        return await self.db.get(BuildSession, sid)

    async def _latest_report(self, task_id: UUID) -> PaTaskReport | None:
        """最新有效报告；历史 adapter 自动 ready 行不再视为完成，只作进度兼容。"""
        return (
            await self.db.execute(
                select(PaTaskReport)
                .where(
                    PaTaskReport.task_id == task_id,
                    PaTaskReport.source != "adapter",
                )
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

    async def _latest_input(self, task_id: UUID) -> PaTaskInput | None:
        return (
            await self.db.execute(
                select(PaTaskInput)
                .where(PaTaskInput.task_id == task_id)
                .order_by(PaTaskInput.created_at.desc(), PaTaskInput.id.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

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
        if (task.meta or {}).get("prepare_failed"):
            return "failed"
        if pending:
            return "needs_you"
        if (task.meta or {}).get("recovering"):
            return "working"
        if session is not None and session.status == "interrupted":
            return "interrupted"
        latest_input = await self._latest_input(task.id)
        if latest_input is not None and latest_input.status == "failed":
            return "blocked"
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
            if new_stage in TERMINAL_STAGES and session is not None:
                meta = dict(session.meta or {})
                if str(meta.get("pa_active_task_id") or "") == str(task.id):
                    meta.pop("pa_active_task_id", None)
                    session.meta = meta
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
        latest_input = await self._latest_input(task.id)
        stage = task.stage
        stage_detail = ""
        if stage == "needs_you" and pending:
            stage_detail = (
                "answer"
                if pending[0].kind == "question"
                else "approval"
                if pending[0].kind == "approval"
                else "review"
            )
        elif latest_report is not None and latest_report.state == "waiting" and not pending:
            stage_detail = "review"
        elif stage == "blocked" and latest_input is not None and latest_input.status == "failed":
            stage_detail = "delivery"
        elif stage == "working" and (task.meta or {}).get("recovering"):
            stage_detail = "recovering"
        elif stage == "review_ready" and latest_report is not None:
            evidence = latest_report.evidence or {}
            if evidence.get("pr") or evidence.get("urls") or evidence.get("pull_request"):
                stage_detail = "pr"
        actions = self.allowed_actions(stage, pending)
        if (task.meta or {}).get("prepare_failed"):
            actions = ["stop"]
        contract = (task.meta or {}).get("deliverable_contract")
        contract_out = dict(contract) if isinstance(contract, dict) else None
        out: dict[str, Any] = {
            "id": str(task.id),
            "title": task.title,
            "goal": task.goal,
            "acceptance": task.acceptance or [],
            "origin": task.origin or {},
            "project_ref": task.project_ref or {},
            "context_refs": task.context_refs or [],
            "deliverable_contract": contract_out,
            "deliverable_preset": (
                contract_out.get("preset") if contract_out is not None else None
            ),
            "context_truncated": bool((task.meta or {}).get("context_truncated")),
            "capability_profile": task.capability_profile,
            "model_binding": task.model_binding,
            "network": getattr(task, "network", None),
            "budget": task.budget or {},
            "approval_policy": task.approval_policy,
            "proactive": task.proactive,
            "stage": stage,
            "stage_detail": stage_detail,
            "allowed_actions": actions,
            "build_session_id": str(task.build_session_id) if task.build_session_id else None,
            "workspace_id": str(task.workspace_id) if getattr(task, "workspace_id", None) else None,
            "session_id": str(task.session_id) if getattr(task, "session_id", None) else (
                str(task.build_session_id) if task.build_session_id else None
            ),
            "build_session_status": session.status if session else None,
            "prompt_revision": (task.meta or {}).get("prompt_revision"),
            "latest_report": serialize_report(latest_report) if latest_report else None,
            "pending_attention": serialize_attention(pending[0]) if pending else None,
            "created_at": _iso(task.created_at),
            "updated_at": _iso(task.updated_at),
            "ended_at": _iso(task.ended_at),
            "meta": {
                k: v
                for k, v in (task.meta or {}).items()
                if k
                in (
                    "last_error",
                    "context_truncated",
                    "had_run",
                    "workspace_mode",
                    "worktree_path",
                    "prepare",
                    "queued_for_slot",
                    "running_jobs",
                    "recovering",
                    "prompt_revision",
                    "skill_roots",
                    "agents_files",
                    "preflight_waived",
                    "memory_snapshot",
                    "memory_preferences",
                    "task_profile",
                )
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
            if (
                contract_out is not None
                and latest_report is not None
                and latest_report.state == "ready"
            ):
                out["preflight"] = await run_preflight(
                    self.db, task, latest_report, contract_out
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
    async def active_task_for_session(self, session: BuildSession) -> PaTask | None:
        """同一会话最多一个活跃工作项：优先 meta 指针，否则取最新非终态任务。"""
        return await resolve_active_task(self.db, session)

    async def primary_session_for(self, workspace: BuildWorkspace) -> BuildSession | None:
        primary_raw = (workspace.meta or {}).get("pa_primary_session_id")
        if primary_raw:
            try:
                sid = UUID(str(primary_raw))
            except ValueError:
                sid = None
            if sid is not None:
                session = await self.db.get(BuildSession, sid)
                if (
                    session is not None
                    and session.workspace_id == workspace.id
                    and getattr(session, "kind", "build") != "creator"
                    and not bool(getattr(session, "archived", False))
                ):
                    return session
        return (
            await self.db.execute(
                select(BuildSession)
                .where(
                    BuildSession.workspace_id == workspace.id,
                    BuildSession.kind != "creator",
                    BuildSession.archived.is_(False),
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
            ):
                raise HTTPException(status_code=404, detail="会话不存在")
            return session
        return await self.primary_session_for(workspace)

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
            if build_projects.is_archived_workspace(row):
                raise HTTPException(status_code=409, detail="项目已归档，请先恢复后再派发")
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
        delivery_contract = resolve_contract(spec.deliverable_preset)
        network = _normalize_task_network(spec.network)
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
        dispatch_mode = str(getattr(spec, "dispatch_mode", "auto") or "auto")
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
            acceptance=_clean_lines(spec.acceptance),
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
                "project_id": str(workspace.id),
                "workspace_id": str(workspace.id),
                "workspace_mode": project_ref["workspace_mode"],
                "dispatch_mode": dispatch_mode,
                "deliverable_contract": delivery_contract,
                "task_profile": spec.task_profile,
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
                "capability_profile": task.capability_profile,
                "model_binding": task.model_binding,
                "network": network,
                "approval_policy": task.approval_policy,
                "deliverable_contract": delivery_contract,
                "task_profile": spec.task_profile,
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

    async def list_tasks(
        self,
        user: User,
        *,
        stage: str | None = None,
        project_id: str | None = None,
        workspace_id: str | None = None,
        session_id: str | None = None,
        model: str | None = None,
        q: str = "",
        since: str | None = None,
        until: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        limit = max(1, min(int(limit), 200))
        offset = max(0, int(offset))
        conds = [PaTask.user_id == user.id]
        if getattr(user, "tenant_id", None) is not None:
            conds.append(
                or_(
                    PaTask.tenant_id == user.tenant_id,
                    PaTask.tenant_id.is_(None),
                )
            )
        if stage:
            conds.append(PaTask.stage == stage)
        if project_id:
            try:
                conds.append(PaTask.project_ref["project_id"].astext == str(UUID(str(project_id))))
            except ValueError:
                conds.append(PaTask.project_ref["project_id"].astext == str(project_id))
        if workspace_id:
            try:
                conds.append(PaTask.workspace_id == UUID(str(workspace_id)))
            except ValueError:
                conds.append(PaTask.project_ref["workspace_id"].astext == str(workspace_id))
        if session_id:
            try:
                conds.append(PaTask.session_id == UUID(str(session_id)))
            except ValueError:
                raise HTTPException(status_code=422, detail="session_id 不合法")
        if model:
            conds.append(PaTask.model_binding == model)
        for raw, op in ((since, "since"), (until, "until")):
            if not raw:
                continue
            try:
                dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=f"{op} 不是合法时间") from exc
            conds.append(
                PaTask.created_at >= dt if op == "since" else PaTask.created_at <= dt
            )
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
        return {
            "task": task_out,
            "events": [serialize_task_event(row) for row in rows],
            "has_more": has_more,
            "reports": [redact(serialize_report(row)) for row in reports],
            "evidence": [redact(serialize_evidence(row)) for row in evidence],
            "attentions": [redact(serialize_attention(row)) for row in attentions],
        }

    # ── 报告 / 注意力 / 证据 ─────────────────────────────────────────
    async def _create_attention_row(
        self,
        task: PaTask | None = None,
        *,
        kind: str,
        human_action: str,
        details: dict[str, Any] | None = None,
        options: list[Any] | None = None,
        reply_to: str | None = None,
        expires_at: datetime | None = None,
        user_id: int | None = None,
        workspace_id: UUID | None = None,
        session_id: UUID | None = None,
        title: str | None = None,
        commit: bool = True,
    ) -> PaAttention:
        owner_id = task.user_id if task is not None else user_id
        if owner_id is None:
            raise ValueError("attention 需要 user_id 或 task")
        row = PaAttention(
            task_id=task.id if task is not None else None,
            workspace_id=(
                workspace_id
                if workspace_id is not None
                else (
                    (task.project_ref or {}).get("workspace_id")
                    if task is not None
                    else None
                )
            ),
            session_id=session_id if session_id is not None else (
                task.build_session_id if task is not None else None
            ),
            user_id=owner_id,
            kind=kind[:32],
            human_action=(human_action or "").strip()[:4000] or "需要你的决定",
            details=dict(details or {}),
            options=list(options or []),
            status="pending",
            reply_to=reply_to,
            expires_at=expires_at,
        )
        # task.project_ref 里的 workspace_id 是字符串；仅在确实是 UUID 时转换
        if isinstance(row.workspace_id, str):
            try:
                row.workspace_id = UUID(row.workspace_id)
            except ValueError:
                row.workspace_id = None
        self.db.add(row)
        await self.db.commit()
        await self.db.refresh(row)
        if task is not None:
            await self._append_event(
                task.id, "task/attention", {"attention": serialize_attention(row)}
            )
        await self._ensure_notification(
            user_id=owner_id,
            task_id=task.id if task is not None else None,
            attention_id=row.id,
            kind=f"attention:{row.kind}",
            dedupe_key=f"attention:{row.id}",
            title=f"需要你：{(title or (task.title if task is not None else '会话'))[:180]}",
            body=row.human_action,
            payload={
                "task_id": str(task.id) if task is not None else None,
                "workspace_id": str(row.workspace_id) if row.workspace_id else None,
                "session_id": str(row.session_id) if row.session_id else None,
                "attention_id": str(row.id),
                "kind": row.kind,
            },
        )
        if commit:
            await self.db.commit()
            if task is not None:
                await self._refresh_stage(task, reason="attention_created")
        return row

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
        tasks: dict[UUID, PaTask] = {}
        task_ids = {row.task_id for row in rows if row.task_id is not None}
        if task_ids:
            task_rows = (
                await self.db.execute(select(PaTask).where(PaTask.id.in_(task_ids)))
            ).scalars().all()
            tasks = {row.id: row for row in task_rows}
        workspace_ids = {row.workspace_id for row in rows if row.workspace_id is not None}
        for task in tasks.values():
            raw = (task.project_ref or {}).get("workspace_id")
            if raw:
                try:
                    workspace_ids.add(UUID(str(raw)))
                except ValueError:
                    pass
        workspaces: dict[UUID, BuildWorkspace] = {}
        if workspace_ids:
            ws_rows = (
                await self.db.execute(
                    select(BuildWorkspace).where(BuildWorkspace.id.in_(workspace_ids))
                )
            ).scalars().all()
            workspaces = {row.id: row for row in ws_rows}
        session_ids = {row.session_id for row in rows if row.session_id is not None}
        for task in tasks.values():
            if task.build_session_id is not None:
                session_ids.add(task.build_session_id)
        sessions: dict[UUID, BuildSession] = {}
        if session_ids:
            ss_rows = (
                await self.db.execute(
                    select(BuildSession).where(BuildSession.id.in_(session_ids))
                )
            ).scalars().all()
            sessions = {row.id: row for row in ss_rows}
        items = []
        for row in rows:
            out = serialize_attention(row)
            task = tasks.get(row.task_id) if row.task_id else None
            if task is not None:
                out["task_title"] = task.title
                out["task_stage"] = task.stage
                out["build_session_id"] = str(task.build_session_id) if task.build_session_id else None
                out["source_type"] = "task"
            else:
                out["source_type"] = "session"
            ws_id = row.workspace_id
            if ws_id is None and task is not None:
                raw = (task.project_ref or {}).get("workspace_id")
                if raw:
                    try:
                        ws_id = UUID(str(raw))
                    except ValueError:
                        ws_id = None
            workspace = workspaces.get(ws_id) if ws_id else None
            if workspace is not None:
                out["workspace_id"] = str(workspace.id)
                out["project_name"] = workspace.name
            session_id = row.session_id or (task.build_session_id if task is not None else None)
            session = sessions.get(session_id) if session_id else None
            if session is not None:
                out["session_id"] = str(session.id)
                out["session_title"] = session.title
                if out.get("build_session_id") is None:
                    out["build_session_id"] = str(session.id)
                if out.get("task_stage") is None:
                    out["task_stage"] = session.status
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
        task = await self.db.get(PaTask, row.task_id) if row.task_id else None
        if task is not None:
            await self._append_event(
                task.id,
                "task/attention_answered",
                {"attention_id": str(row.id), "kind": row.kind, "response": response},
            )
            await self._refresh_stage(task, reason="attention_answered")
            await self._enqueue_memory_reflect(
                task, attention_id=str(row.id), source_kind="attention"
            )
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
        task = await self.db.get(PaTask, row.task_id) if row.task_id else None
        if task is not None:
            await self._append_event(
                task.id,
                "task/attention_closed",
                {"attention_id": str(row.id), "kind": row.kind, "status": row.status},
            )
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
        task = await self.db.get(PaTask, row.task_id) if row.task_id else None
        if row.task_id and task is None:
            raise HTTPException(status_code=404, detail="任务不存在")
        session_id = row.session_id or (task.build_session_id if task is not None else None)
        if row.reply_to and session_id:
            from src.build.dsh import get_supervisor  # noqa: PLC0415

            if supervisor is None:
                supervisor = get_supervisor()
            normalized = self._normalize_attention_response(row, body)
            try:
                await supervisor.respond_interaction(
                    user, str(session_id), row.reply_to, normalized
                )
            except RuntimeError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            await self.db.refresh(row)
            if row.status == "pending":
                # hook 没跑（例如旧路径或测试）时补一次落库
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
        if body.request_id:
            existing = (
                await self.db.execute(
                    select(PaTaskInput).where(
                        PaTaskInput.task_id == task.id,
                        PaTaskInput.request_id == body.request_id,
                    )
                )
            ).scalar_one_or_none()
            if existing is not None:
                return await self._serialize_task(task, detail=True)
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
            waiver: dict[str, Any] | None = None
            await self._collect_auto_evidence(task)
            contract = (task.meta or {}).get("deliverable_contract")
            if (
                isinstance(contract, dict)
                and latest_report is not None
                and latest_report.state == "ready"
            ):
                preflight = await run_preflight(
                    self.db, task, latest_report, contract
                )
                if not preflight["ok"]:
                    reason = str((body.meta or {}).get("preflight_override_reason") or "").strip()
                    if not reason:
                        messages = "；".join(
                            str(item.get("message") or item.get("code"))
                            for item in preflight["findings"][:5]
                        )
                        raise HTTPException(
                            status_code=409,
                            detail=(
                                f"交付前检查未通过：{messages}。"
                                "请修复后重试，或显式忽略并完成（需填写原因）。"
                            ),
                        )
                    waiver = {
                        "reason": reason[:500],
                        "findings": preflight["findings"][:20],
                        "contract": contract,
                        "waived_at": _now().isoformat(),
                        "waived_by": user.id,
                    }
            task.meta = {**(task.meta or {}), "manually_done": True, "awaiting_new_report": False}
            if waiver is not None:
                task.meta = {**task.meta, "preflight_waived": waiver}
                self.db.add(
                    PluginAudit(
                        tenant_id=user.tenant_id,
                        user_id=user.id,
                        profile="pa-delivery",
                        action="preflight_waive",
                        target=str(task.id)[:255],
                        status="ok",
                        detail={
                            "preset": (waiver["contract"] or {}).get("preset"),
                            "version": (waiver["contract"] or {}).get("version"),
                            "reason": waiver["reason"],
                            "findings": [
                                item.get("code") for item in waiver["findings"]
                            ],
                        },
                    )
                )
            task.ended_at = _now()
            task.stage = "done"
            for item in pending:
                await self.mark_attention_closed(item.id, status="cancelled", response={"resolved_by": "done"})
            await self._append_event(
                task.id, "task/control", {"action": "done", "request_id": body.request_id}
            )
            if waiver is not None:
                await self._append_event(
                    task.id,
                    "task/preflight_waived",
                    {
                        "reason": waiver["reason"],
                        "findings": waiver["findings"],
                        "preset": (waiver["contract"] or {}).get("preset"),
                    },
                )
            await self.db.commit()
            await self._refresh_stage(task, reason="control:done")
            await self._enqueue_memory_reflect(task, source_kind="task_control")
            await self.db.refresh(task)
            if supervisor is not None:
                await self.drain_queued_tasks(user, supervisor=supervisor)
            return await self._serialize_task(task, detail=True)

        if body.action == "stop":
            if session is not None:
                from src.build.dsh import get_supervisor  # noqa: PLC0415

                sup = supervisor or get_supervisor()
                try:
                    await sup.cancel_session(user, str(session.id))
                except Exception:  # noqa: BLE001 取消要尽量落账
                    pass
            task.meta = {**(task.meta or {}), "control_stopped": True, "awaiting_new_report": False}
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
            if supervisor is not None:
                await self.drain_queued_tasks(user, supervisor=supervisor)
            return await self._serialize_task(task, detail=True)

        if session is None or not task.build_session_id:
            raise HTTPException(status_code=409, detail="任务没有关联构建会话")
        if supervisor is None:
            from src.build.dsh import get_supervisor  # noqa: PLC0415

            supervisor = get_supervisor()
        # 人发来的控制运行占额外优先槽：先持久化标记再交给 Build reserve_run。
        session.meta = {**(session.meta or {}), "pa_human_priority": True}
        await self.db.commit()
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
                prompt, memory_pref_meta = apply_memory_preferences_to_prompt(prompt, user)
                task.meta = {**(task.meta or {}), "memory_preferences": memory_pref_meta}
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
        finally:
            if session is not None:
                session.meta = {
                    k: v
                    for k, v in (session.meta or {}).items()
                    if k != "pa_human_priority"
                }
                try:
                    await self.db.commit()
                except Exception:  # noqa: BLE001
                    await self.db.rollback()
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
        meta = dict(task.meta or {})
        meta.pop("control_stopped", None)
        meta.pop("manually_done", None)
        if body.action == "continue" and stage == "interrupted":
            meta["recovering"] = True
        else:
            meta.pop("recovering", None)
        task.meta = {
            **meta,
            "had_run": True,
            "awaiting_new_report": True,
            "last_run_id": str(result.get("run_id") or ""),
        }
        task.ended_at = None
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

    # ── Amy 工具/入口 ───────────────────────────────────────────────
    # ── 持久 effect/outbox、输入投递与健康 ──────────────────────────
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

    # ── 数据中台：导出 / 回放 / 清理 ────────────────────────────────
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

    async def delete_task_data(self, user: User, task_id: str) -> dict[str, Any]:
        task = await self._load_task(user, task_id)
        tid = str(task.id)
        title = task.title
        await self.db.delete(task)
        self.db.add(
            PluginAudit(
                tenant_id=user.tenant_id,
                user_id=user.id,
                profile="pa-retention",
                action="task_data_delete",
                target=tid[:255],
                status="ok",
                detail={"task_id": tid, "title": title[:200]},
            )
        )
        await self.db.commit()
        return {"ok": True, "deleted_task_id": tid}

    async def purge_expired_tasks(self, user: User, days: int) -> dict[str, Any]:
        if int(days) <= 0:
            raise HTTPException(status_code=422, detail="days 必须大于 0")
        cutoff = _now() - timedelta(days=int(days))
        rows = (
            await self.db.execute(
                select(PaTask).where(
                    PaTask.user_id == user.id,
                    PaTask.created_at < cutoff,
                )
            )
        ).scalars().all()
        deleted = []
        for task in rows:
            deleted.append(str(task.id))
            await self.delete_task_data(user, str(task.id))
        return {"ok": True, "deleted": len(deleted), "task_ids": deleted}

    # ── 提示词版本（不可变、baseRevision、preview/diff/rollback）────────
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

    async def amy_propose_task(self, user: User, body: AmyProposeIn) -> dict[str, Any]:
        workspace = await self._resolve_workspace(user, {"project_id": body.project_id} if body.project_id else {})
        message = body.message.strip()
        title = (body.title or "").strip()
        if not title:
            first = next((line.strip() for line in message.splitlines() if line.strip()), "任务")
            title = " ".join(first.lstrip("#>*-+ ").split())[:60]
        from src.personal.service import PersonalService  # noqa: PLC0415

        recalled = await PersonalService(self.db).recall(
            user, message, limit=4, companion_id=None
        )
        context_refs = [
            {
                "type": "personal_quote",
                "event_id": item["event_id"],
                "label": (item.get("excerpt") or item["event_id"])[:120],
            }
            for item in recalled.get("items") or []
        ]
        spec = TaskSpecIn(
            title=title,
            goal=message,
            acceptance=list(DEFAULT_TASK_ACCEPTANCE),
            origin={"source": "amy", "message_excerpt": message[:200]},
            project_ref={"project_id": str(workspace.id), "workspace_mode": "existing"},
            context_refs=context_refs,
            task_profile=body.task_profile,
        )
        from src.build.service import BuildService  # noqa: PLC0415

        project_caps = BuildService.serialize_workspace(workspace)["capabilities"]
        return {
            "spec": spec.model_dump(),
            "project": {
                "id": str(workspace.id),
                "name": workspace.name,
                "root_path": getattr(workspace, "root_path", "") or workspace.path,
                "capabilities": project_caps,
            },
        }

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

    async def amy_task_summary(self, user: User, task_id: str) -> dict[str, Any]:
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
