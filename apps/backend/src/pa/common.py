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
    template = (task.meta or {}).get("task_template")
    template_instructions = ""
    if isinstance(template, dict):
        template_instructions = str(template.get("instructions") or "").strip()
        if template_instructions:
            lines.append(f"任务模板：{template.get('name') or '自定义'}")
            lines.append(template_instructions)
    if task_meta_contract := (task.meta or {}).get("deliverable_contract"):
        contract_lines = contract_prompt_lines(task_meta_contract if isinstance(task_meta_contract, dict) else None)
        if contract_lines:
            lines.append("")
            lines.extend(contract_lines)
    if (task.meta or {}).get("task_profile") == "deep_research" and not template_instructions:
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
