"""Amy 统一入口的 Turn 编排：意图、范围、引用、任务/记忆提案与回答流。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from json import dumps
from time import perf_counter
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import inspect as sa_inspect
from sqlalchemy import select, update

from src.activity import service as activity
from src.attachments import (
    attachment_metadata,
    chat_user_content,
    validate_attachment_budget,
)
from src.client import TaskType
from src.chat.dto import ChatRequest
from src.context_taint import (
    merge_taint_summaries,
    message_meta_taint,
    summarize_taint,
)
from src.chat.history import ChatHistoryService
from src.config import max_history_messages, max_model_len
from src.inference import usage as inference_usage
from src.amy.intent import (
    asks_personal_memory,
    detect_citation_usage,
    should_retrieve_kb,
    strip_memory_prefix,
)
from src.personal.companions import (
    get_companion,
    normalize_companion_id,
    render_companion_profile,
)
from src.personal.pipeline import parse_explicit_command as parse_memory_command
from src.personal.charter import (
    PersonalCharterDocument,
    current_charter_for_user,
)
from src.amy.metrics import record_metric
from src.amy.retrieval import retrieve_with_policy
from src.amy.scope import resolve_scope
from src.amy.soul import (
    TASK_POLICY_VERSION,
    SoulDocument,
    build_amy_system_prompt,
)
from src.amy.soul_service import AmySoulService
from src.llm.prompt import wrap_memory_evidence, wrap_reference_material
from src.llm.service import LLMService
from src.llm.streaming import aiter_sync, inference_slot, public_stream_error
from src.middleware.logger import config_logger
from src.models import Conversation, Message, User
from src.pa.dto import AmyProposeIn
from src.pa.service import PaTaskService
from src.user.preferences import (
    preference_snapshot,
    render_memory_preferences,
    render_user_preferences,
)
from src.vector.documents.service import DocumentService


@dataclass
class PreparedAmyTurn:
    user: User
    dto: ChatRequest
    conversation: Conversation
    user_message: Message
    history: list[dict[str, str]]
    intent: str
    intent_source: str
    turn_id: str
    scope: dict[str, Any] | None
    personal: dict[str, Any]
    soul: SoulDocument
    charter: PersonalCharterDocument | None = None
    memory_change: dict[str, Any] | None = None
    memory_mode: str = "auto"
    companion_id: str = "amy"
    companion_name: str = "Amy"
    companion_profile: str = ""
    project_context: str = ""
    project_meta: dict[str, Any] = field(default_factory=dict)
    agent_mode: str | None = None
    agent_policy: Any | None = None
    agent_policy_source: str | None = None
    deep: bool = False
    workspace_id: str | None = None
    context_refs: list[dict[str, Any]] = field(default_factory=list)
    context_text: str = ""
    context_taint: dict[str, Any] = field(default_factory=dict)
    history_taint: dict[str, Any] = field(default_factory=dict)


def sse(event_type: str, **payload) -> str:
    return f"data: {dumps({'type': event_type, **payload}, ensure_ascii=False, default=str)}\n\n"


async def _load_history(
    history_service: ChatHistoryService, conversation_id, limit: int | None = None
) -> tuple[list[dict[str, str]], dict[str, Any]]:
    max_items = int(limit or max_history_messages or 20)
    rows = (
        await history_service.relation_db.execute(
            select(Message)
            .where(Message.conversation_id == conversation_id)
            .order_by(Message.created_at.desc(), Message.id.desc())
            .limit(max_items)
        )
    ).scalars().all()
    history = []
    history_taints: list[dict[str, Any]] = []
    for row in reversed(rows):
        if row.role not in ("user", "assistant"):
            continue
        content = (row.content or "").strip()
        if not content:
            continue
        history.append({"role": row.role, "content": content})
        history_taints.append(message_meta_taint(row.meta or {}))
    return history, merge_taint_summaries(*history_taints)


def _memory_usage(prepared: PreparedAmyTurn, answer_text: str) -> dict[str, list[str]]:
    """从最终回答中识别被引用的个人记忆（使用 [citation_id] 标记）。"""
    refs = [
        ref
        for ref in (getattr(prepared, "personal", None) or {}).get("references") or []
        if isinstance(ref, dict)
    ]
    text = answer_text or ""
    event_ids: list[str] = []
    memory_ids: list[str] = []
    for ref in refs:
        cid = str(ref.get("id") or "").strip()
        if not cid or f"[{cid}]" not in text:
            continue
        if cid not in event_ids:
            event_ids.append(cid)
        memory_id = str(ref.get("memory_id") or "").strip()
        if memory_id and memory_id not in memory_ids:
            memory_ids.append(memory_id)
    return {"event_ids": event_ids, "memory_ids": memory_ids}


async def _mark_memory_used(
    history_service: ChatHistoryService,
    prepared: PreparedAmyTurn,
    usage: dict[str, list[str]],
) -> None:
    """把本轮实际被引用的记忆写回 use_count/cited_count（失败不影响回答）。"""
    memory_ids = [str(mid) for mid in (usage.get("memory_ids") or []) if mid]
    if not memory_ids:
        return
    db = getattr(history_service, "relation_db", None)
    if db is None or not hasattr(db, "execute"):
        return
    try:
        from src.personal.projection import MemoryProjection  # noqa: PLC0415
        from src.personal.service import PersonalService  # noqa: PLC0415

        tenant_id = await PersonalService(db).tenant_id(prepared.user)
        if tenant_id is None:
            return
        await MemoryProjection(db).mark_used(
            int(tenant_id), memory_ids, cited_ids=memory_ids
        )
    except Exception as exc:  # noqa: BLE001 使用归属失败不阻塞回答
        try:
            await db.rollback()
        except Exception:  # noqa: BLE001
            pass
        config_logger.warning("mark memory used failed: %s", type(exc).__name__)


async def prepare_amy_turn(
    *,
    user: User,
    dto: ChatRequest,
    history_service: ChatHistoryService,
    perm_service,
    personal_service,
) -> PreparedAmyTurn:
    """校验、判定意图与范围、创建用户消息；在流开始前完成，HTTP 错误能正常返回。"""
    validate_attachment_budget(dto.attachments)
    soul = await AmySoulService(history_service.relation_db).current_snapshot()
    charter = await current_charter_for_user(history_service.relation_db, user)
    # UI no longer exposes intent modes: direct answer is the default route.
    # Kept as an internal compatibility field for legacy PreparedAmyTurn fixtures.
    intent, intent_source = "answer", "auto"
    try:
        conversation = await history_service.ensure_conversation(
            dto.conversation_id,
            mode="amy",
            title=dto.message[:40],
            user_id=user.id,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail="该会话不属于当前用户") from exc
    if conversation.mode != "amy":
        raise HTTPException(
            status_code=409,
            detail="该会话不是 Amy 统一线程；请新建线程或在现有统一线程中继续",
        )

    history, history_taint = await _load_history(history_service, conversation.id)

    db = history_service.relation_db
    # 共享 workspace 绑定：显式 workspace_id（兼容 project_id）校验可读并写入 conversation.meta；
    # 已绑定线程拒绝跨工作区串上下文；未显式指定的旧线程沿用会话原绑定。
    from src.build import projects as build_projects  # noqa: PLC0415
    from src.build import workspace_access  # noqa: PLC0415

    bound_ws = str((conversation.meta or {}).get("workspace_id") or "").strip() or None
    requested_ws = str(
        getattr(dto, "workspace_id", None) or getattr(dto, "project_id", None) or ""
    ).strip() or None
    effective_workspace_id: str | None = bound_ws
    workspace_meta_change = False
    if requested_ws:
        ws_row = await workspace_access.load_workspace(
            db, user, requested_ws, permission="read"
        )
        if build_projects.is_archived_workspace(ws_row):
            raise HTTPException(status_code=422, detail="工作区已归档，不能用于 Amy 对话")
        if bound_ws and bound_ws != str(ws_row.id):
            raise HTTPException(
                status_code=409, detail="该线程已绑定其他工作区，请新建线程后切换"
            )
        effective_workspace_id = str(ws_row.id)
        workspace_meta_change = bound_ws != effective_workspace_id
    context_refs_resolved: list[dict[str, Any]] = []
    context_text = ""
    raw_context_refs = list(getattr(dto, "context_refs", []) or [])
    resolved_taint: dict[str, Any] = summarize_taint([])
    if raw_context_refs:
        from src.build.context import ContextResolver  # noqa: PLC0415

        resolved_context = await ContextResolver(db).resolve(user, raw_context_refs)
        context_refs_resolved = resolved_context["refs"]
        context_text = resolved_context["text"]
        if isinstance(resolved_context.get("taint"), dict):
            resolved_taint = resolved_context["taint"]
    attachment_taint = summarize_taint(
        [("untrusted", True)] * len(getattr(dto, "attachments", []) or [])
    )
    context_taint = merge_taint_summaries(resolved_taint, attachment_taint)
    e2ee_context = getattr(dto, "e2ee_memory", None) or []
    if e2ee_context:
        from src.personal.e2ee import ephemeral_e2ee_context  # noqa: PLC0415

        e2ee_block = ephemeral_e2ee_context(e2ee_context)
        if e2ee_block:
            # 仅本轮 prompt 使用；不写 user_meta/messages/记忆/审计正文。
            context_text = "\n\n".join(
                part for part in (context_text, e2ee_block) if part
            )
    stored_companion = str((conversation.meta or {}).get("companion_id") or "amy")
    requested_companion = dto.companion_id
    if dto.conversation_id and requested_companion:
        if normalize_companion_id(requested_companion) != stored_companion:
            raise HTTPException(
                status_code=409, detail="已有线程不能切换陪伴角色，请新建线程"
            )
    companion_id = (
        normalize_companion_id(requested_companion)
        if requested_companion and not dto.conversation_id
        else stored_companion
    )
    tenant_id_for_companion = getattr(user, "personal_tenant_id", None)
    if tenant_id_for_companion is None:
        try:
            tenant_id_for_companion = await personal_service.tenant_id(user)
        except Exception:  # noqa: BLE001 legacy fixture/user without personal tenant
            tenant_id_for_companion = None
    companion_row = None
    if tenant_id_for_companion is not None:
        companion_row = await get_companion(
            db, int(tenant_id_for_companion), companion_id, allow_archived=False
        )
    companion_name = companion_row.name if companion_row is not None else companion_id

    memory_mode = str(
        dto.memory_mode
        or (conversation.meta or {}).get("memory_mode")
        or "auto"
    )
    if memory_mode not in ("auto", "inject_only", "off"):
        memory_mode = "auto"
    meta_changes: dict[str, Any] = {}
    if effective_workspace_id and workspace_meta_change:
        meta_changes["workspace_id"] = effective_workspace_id
    if dto.memory_mode and (conversation.meta or {}).get("memory_mode") != memory_mode:
        meta_changes["memory_mode"] = memory_mode
    if (conversation.meta or {}).get("companion_id") != companion_id:
        meta_changes["companion_id"] = companion_id
    if meta_changes:
        conversation.meta = {**(conversation.meta or {}), **meta_changes}
        await db.commit()

    # Knowledge base is opt-in: missing/off scope never triggers automatic retrieval.
    if dto.scope is None:
        mode = "off"
        requested = []
    else:
        mode = dto.scope.mode
        requested = [item.model_dump() for item in dto.scope.sources]
    scope = await resolve_scope(
        user,
        history_service.relation_db,
        perm_service,
        mode=mode,
        requested_sources=requested,
    )
    personal: dict[str, Any] = {"prompt": "", "references": [], "event_ids": []}
    if memory_mode != "off":
        try:
            personal = await personal_service.context_for(user, companion_id=companion_id)
        except TypeError:  # legacy fixtures with context_for(user)
            personal = await personal_service.context_for(user)

    from src.agent.policy import resolve_agent_policy  # noqa: PLC0415

    resolved_agent = await resolve_agent_policy(history_service.relation_db, user)

    project_context_text, project_meta = "", {}
    try:
        from src.pa.project_service import amy_project_context  # noqa: PLC0415

        project_context_text, project_meta = await amy_project_context(
            db,
            user,
            dto.message,
            effective_workspace_id or getattr(dto, "project_id", None),
            max_chars=resolved_agent.policy.budgets.project_brief_chars,
        )
    except Exception as exc:  # noqa: BLE001 项目上下文失败不阻塞回答
        config_logger.warning("amy project context failed: %s", exc)

    turn_id = str(uuid4())
    user_meta: dict[str, Any] = {
        "mode": "amy",
        "surface": "amy",
        "turn": {
            "turn_id": turn_id,
            "intent": intent,
            "intent_source": intent_source,
            "kind": "user",
            "scope_mode": scope["mode"] if scope else None,
        },
    }
    if dto.attachments:
        user_meta["attachments"] = attachment_metadata(dto.attachments)
    if effective_workspace_id:
        user_meta["workspace_id"] = effective_workspace_id
    if context_refs_resolved:
        user_meta["context_refs"] = context_refs_resolved
    if context_refs_resolved or getattr(dto, "attachments", None):
        user_meta["context_taint"] = context_taint
    user_message = await history_service.create_message(
        conversation.id, "user", dto.message, meta=user_meta
    )
    memory_change: dict[str, Any] | None = None
    if memory_mode == "auto" and parse_memory_command(dto.message):
        try:
            from src.personal import pipeline as memory_pipeline  # noqa: PLC0415

            tenant_id = await personal_service.tenant_id(user)
            memory_change = await memory_pipeline.handle_explicit_command(
                history_service.relation_db,
                user=user,
                tenant_id=tenant_id,
                text=dto.message,
                companion_id=companion_id,
                source={
                    "source_kind": "message",
                    "source_id": str(user_message.id),
                    "conversation_id": str(conversation.id),
                    "message_id": str(user_message.id),
                    "quote": dto.message,
                },
            )
        except Exception as exc:  # noqa: BLE001 explicit memory command must not break chat
            config_logger.warning("explicit memory command failed: %s", type(exc).__name__)
    return PreparedAmyTurn(
        user=user,
        dto=dto,
        conversation=conversation,
        user_message=user_message,
        history=history,
        intent=intent,
        intent_source=intent_source,
        turn_id=turn_id,
        scope=scope,
        personal=personal,
        soul=soul,
        charter=charter,
        memory_change=memory_change,
        memory_mode=memory_mode,
        companion_id=companion_id,
        companion_name=companion_name,
        companion_profile=render_companion_profile(companion_row),
        project_context=project_context_text,
        project_meta=project_meta,
        agent_mode=resolved_agent.policy.mode,
        agent_policy=resolved_agent.policy,
        agent_policy_source=resolved_agent.mode_source,
        deep=bool(getattr(dto, "deep", False)),
        workspace_id=effective_workspace_id,
        context_refs=context_refs_resolved,
        context_text=context_text,
        context_taint=context_taint,
        history_taint=history_taint,
    )


def _compact_scope(scope: dict[str, Any] | None) -> dict[str, Any] | None:
    if not scope:
        return None
    return {
        "mode": scope.get("mode"),
        "has_kb": bool(scope.get("has_kb")),
        "sources": scope.get("sources") or [],
        "excluded": scope.get("excluded") or [],
        "reason": scope.get("reason"),
    }


def _public_error(exc: Exception) -> tuple[str, str]:
    if isinstance(exc, HTTPException):
        detail = exc.detail if isinstance(exc.detail, str) else f"HTTP {exc.status_code}"
        code = {
            403: "permission_denied",
            404: "not_found",
            409: "scope_incompatible",
            422: "invalid_request",
            429: "busy",
            503: "service_unavailable",
        }.get(exc.status_code, "request_failed")
        return code, detail
    public = public_stream_error(exc)
    if public:
        return "model_unavailable", public
    return "stream_failed", f"生成中断：{type(exc).__name__}"


async def _schedule_memory_extract(
    history_service: ChatHistoryService, pc: PreparedAmyTurn, saved_message: Message
) -> None:
    """Enqueue debounced post-turn memory extraction without blocking/failing chat."""
    if getattr(pc, "memory_mode", "auto") != "auto":
        return
    try:
        from src.personal.worker import schedule_turn_extract  # noqa: PLC0415

        db = getattr(history_service, "relation_db", None)
        if db is None or not hasattr(db, "execute"):
            return
        await schedule_turn_extract(
            db,
            user=pc.user,
            conversation_id=str(pc.conversation.id),
            message_id=str(saved_message.id),
            last_message_at=saved_message.created_at or datetime.now(timezone.utc),
            commit=True,
        )
    except Exception as exc:  # noqa: BLE001 background memory must never break chat
        config_logger.warning("schedule memory extract failed: %s", type(exc).__name__)


async def _save_assistant(
    history_service: ChatHistoryService,
    conversation: Conversation | Any,
    content: str,
    meta: dict[str, Any],
    *,
    status: str | None = None,
    conversation_id: str | UUID | None = None,
) -> Message:
    cid = conversation_id if conversation_id is not None else conversation.id
    saved = await history_service.create_message(
        cid, "assistant", content, status=status, meta=meta
    )
    now = datetime.now(timezone.utc)
    try:
        expired = bool(sa_inspect(conversation).expired)
    except Exception:  # noqa: BLE001 测试用轻量对象
        expired = False
    if not expired:
        conversation.updated_at = now
    else:
        # 请求事务 rollback 后 ORM 实例已过期，直接访问属性会触发异步懒加载。
        await history_service.relation_db.execute(
            update(Conversation)
            .where(Conversation.id == UUID(str(cid)))
            .values(updated_at=now)
        )
    await history_service.relation_db.commit()
    return saved


async def _retrieve_kb(
    *,
    llm_service: LLMService,
    document_service: DocumentService,
    query: str,
    sources: list[dict[str, str]],
    relation_db=None,
    relation_docs=None,
    history: list[dict[str, str]] | None = None,
    intent: str = "answer",
    user_id: int | None = None,
    permission_service=None,
    deep: bool = False,
) -> tuple[list[dict[str, Any]], list[str], dict[str, Any], str | None]:
    if relation_db is None:
        relation_db = getattr(
            getattr(document_service, "relation_service", None), "db", None
        )
    if relation_docs is None:
        relation_docs = getattr(
            getattr(document_service, "relation_service", None), "documentService", None
        )
    if relation_docs is None:
        relation_docs = getattr(
            getattr(llm_service, "relation_service", None), "documentService", None
        )
    from src.retrieval.service import RetrievalService  # noqa: PLC0415

    result = await RetrievalService(
        llm_service=llm_service,
        document_service=document_service,
        relation_db=relation_db,
        relation_docs=relation_docs,
    ).retrieve(
        query=query,
        sources=sources,
        history=history,
        intent=intent,
        user_id=user_id,
        permission_service=permission_service,
        deep=deep,
    )
    return result.citations, result.source_texts, result.trace, result.degraded


def _build_messages(
    prepared: PreparedAmyTurn,
    citations: list[dict[str, Any]],
    source_texts: list[str],
    evidence_status: str,
    evidence_reason: str | None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    from src.agent.context import build_amy_chat_bundle  # noqa: PLC0415

    has_citations = bool(citations)
    bundle = build_amy_chat_bundle(
        prepared,
        citations,
        source_texts,
        evidence_status,
        evidence_reason,
    )
    parts: list[str] = []
    if has_citations:
        parts.append(f"用户问题：{prepared.dto.message}")
    else:
        parts.append(prepared.dto.message)
    parts.extend(bundle.blocks())
    if prepared.context_text:
        parts.append(prepared.context_text)
    user_text = "\n\n".join(parts)
    messages = [
        {"role": "system", "content": bundle.system_prompt},
        *prepared.history,
        {
            "role": "user",
            "content": chat_user_content(user_text, prepared.dto.attachments),
        },
    ]
    return messages, {**bundle.prompt_meta, **bundle.meta}


async def _stream_agent_turn(
    pc: PreparedAmyTurn,
    *,
    history_service: ChatHistoryService,
    policy,
    runtime,
    citations: list[dict[str, Any]],
    source_texts: list[str],
    evidence_status: str,
    evidence_reason: str | None,
    trace: dict[str, Any],
    scope: dict[str, Any],
    meta_turn: dict[str, Any],
    metric,
    partial_box: dict[str, str],
    model_warning: str = "",
):
    from src.amy import agent_runtime as amy_agent  # noqa: PLC0415

    db = history_service.relation_db
    conversation_id = str(pc.conversation.id)
    user_message_id = str(pc.user_message.id)
    activity_user = SimpleNamespace(
        id=int(pc.user.id),
        name=str(getattr(pc.user, "name", "") or ""),
        tenant_id=getattr(pc.user, "tenant_id", None),
    )
    binding = await amy_agent.ensure_conversation_binding(
        db,
        pc.user,
        pc.conversation,
        project_id=getattr(pc.dto, "project_id", None),
        workspace_id=getattr(pc, "workspace_id", None),
        message=pc.dto.message,
        policy=policy,
        exclude_message_id=user_message_id,
    )
    session = binding.session
    workspace = binding.workspace
    await amy_agent.sync_session_policy(db, session, policy, runtime=runtime)
    context_text, ctx_meta = amy_agent.build_agent_context(
        pc, binding, citations, source_texts, evidence_status, evidence_reason, policy
    )
    if getattr(pc, "context_text", ""):
        context_text = "\n\n".join(
            part for part in (context_text, pc.context_text) if part
        )
    meta_turn.update(
        {
            "route": "agent",
            "agent_mode": "agent",
            "agent_session_id": str(session.id),
            "agent_workspace_id": str(workspace.id),
            "agent_workspace_name": workspace.name,
            "agent_permission": policy.permission,
            "agent_model_role": policy.model_role,
            "agent_policy_source": getattr(pc, "agent_policy_source", None) or "admin",
            "agent_model_degraded": bool(model_warning),
            "agent_model_degraded_reason": model_warning or None,
            **ctx_meta,
            "status": "streaming",
        }
    )
    yield sse(
        "agent_mode",
        mode="agent",
        workspace_id=str(workspace.id),
        workspace_name=workspace.name,
        permission=policy.permission,
        model_role=policy.model_role,
        workspace_reason=binding.workspace_reason,
        model_degraded=bool(model_warning),
        model_degraded_reason=model_warning or None,
    )
    attachments = (
        [
            a.model_dump() if hasattr(a, "model_dump") else dict(a)
            for a in pc.dto.attachments
        ]
        if pc.dto.attachments
        else None
    )
    started = await runtime.start_turn(
        pc.user,
        str(session.id),
        pc.dto.message,
        attachments,
        context_text=context_text,
    )
    run_id = str(started["run_id"])
    meta_turn["agent_run_id"] = run_id
    assistant_content = ""
    tool_log: list[dict[str, Any]] = []
    interactions: list[dict[str, Any]] = []
    usage: dict[str, Any] | None = None
    cancelled = False
    finished = False
    try:
        yield sse("agent_run", agent_session_id=str(session.id), run_id=run_id)
        async for event in runtime.iter_run_events(
            str(session.id),
            run_id,
            timeout_seconds=int(getattr(policy.budgets, "turn_timeout_seconds", 900)),
            max_turns=int(getattr(policy.budgets, "max_turns", 12)),
        ):
            etype = event.get("type")
            if etype == "token":
                delta = str(event.get("text") or "")
                if delta:
                    assistant_content += delta
                    partial_box["content"] = assistant_content
                    yield sse("token", content=delta)
            elif etype == "message":
                text = str(event.get("text") or "")
                if text:
                    if text.startswith(assistant_content):
                        delta = text[len(assistant_content) :]
                        if delta:
                            assistant_content += delta
                            yield sse("token", content=delta)
                    elif not assistant_content:
                        assistant_content = text
                        yield sse("token", content=text)
                    else:
                        # 最终回答覆盖中间进度说明时，必须显式通知已连接前端替换气泡文本
                        assistant_content = text
                        yield sse("message_replace", content=text)
                    partial_box["content"] = assistant_content
                if isinstance(event.get("usage"), dict):
                    usage = event["usage"]
                    yield sse("usage", usage=usage)
            elif etype in ("tool_call", "tool_result"):
                entry = {
                    key: value
                    for key, value in event.items()
                    if key not in ("type", "seq", "run_id")
                }
                if len(tool_log) < 80:
                    tool_log.append({"type": etype, **entry})
                yield sse(etype, **entry)
            elif etype == "interaction":
                item = {
                    key: value
                    for key, value in event.items()
                    if key not in ("type", "seq", "run_id")
                }
                item["status"] = "pending"
                if len(interactions) < 20:
                    interactions.append(item)
                yield sse("interaction", **item)
            elif etype == "interaction_closed":
                item = {
                    key: value
                    for key, value in event.items()
                    if key not in ("type", "seq", "run_id")
                }
                for existing in interactions:
                    if existing.get("interaction_id") == item.get("interaction_id"):
                        existing["status"] = item.get("status") or "answered"
                yield sse("interaction_closed", **item)
            elif etype == "cancelled":
                cancelled = True
                break
            elif etype == "error":
                raise RuntimeError(str(event.get("message") or "智能体运行失败"))
            elif etype == "done":
                break
        finished = True
    finally:
        if not finished and not cancelled:
            try:
                await runtime.cancel_session(pc.user, str(session.id))
            except Exception:  # noqa: BLE001
                pass
    if cancelled:
        meta_turn.update(
            status="cancelled",
            error={"code": "cancelled", "message": "已取消"},
            agent_tool_summary=tool_log[:20],
            agent_interactions=interactions,
            agent_usage=usage or {},
            citations=[],
        )
        saved = await _save_assistant(
            history_service,
            pc.conversation,
            assistant_content,
            {"mode": "amy", "surface": "amy", "turn": meta_turn},
            status="failed",
            conversation_id=conversation_id,
        )
        await activity.record_chat(
            user=activity_user,
            mode="amy",
            prompt=pc.dto.message,
            conversation_id=conversation_id,
            message_id=str(saved.id),
            references=[],
            status="failed",
            extra={
                "intent": pc.intent,
                "intent_source": pc.intent_source,
                "agent_mode": "agent",
                "error": "cancelled",
            },
        )
        metric("failed", scope=scope, error_code="cancelled")
        yield sse(
            "error",
            code="cancelled",
            message="已取消",
            retryable=False,
            partial=bool(assistant_content),
        )
        yield sse(
            "done",
            conversation_id=conversation_id,
            turn_id=pc.turn_id,
            message_id=str(saved.id),
        )
        return
    if not assistant_content.strip():
        raise RuntimeError("empty model answer")
    if citations:
        citations, any_cited = detect_citation_usage(assistant_content, citations)
        trace["cited"] = sum(1 for item in citations if item.get("usage") == "cited")
        trace["citation_detected"] = any_cited
        yield sse("citation", data=citations, final=True)
    memory_usage = _memory_usage(pc, assistant_content)
    meta_turn.update(
        kind="answer",
        status="done",
        citations=citations,
        retrieval_trace_summary=trace,
        evidence_status=evidence_status,
        evidence_reason=evidence_reason,
        memory_context=pc.personal.get("references") or [],
        memory_used_ids=memory_usage["event_ids"],
        project_context=getattr(pc, "project_meta", {}) or {},
        agent_tool_summary=tool_log[:20],
        agent_interactions=interactions,
        agent_usage=usage or {},
    )
    saved_message = await _save_assistant(
        history_service,
        pc.conversation,
        assistant_content,
        {"mode": "amy", "surface": "amy", "turn": meta_turn},
        conversation_id=conversation_id,
    )
    await _mark_memory_used(history_service, pc, memory_usage)
    await _schedule_memory_extract(history_service, pc, saved_message)
    await activity.record_chat(
        user=activity_user,
        mode="amy",
        prompt=pc.dto.message,
        conversation_id=conversation_id,
        message_id=str(saved_message.id),
        references=citations,
        status="done",
        extra={
            "intent": pc.intent,
            "intent_source": pc.intent_source,
            "evidence_status": evidence_status,
            "agent_mode": "agent",
            "agent_session_id": str(session.id),
        },
    )
    metric(
        "answered",
        scope=scope,
        trace=trace,
        citations=citations,
        evidence_status=evidence_status,
    )
    yield sse(
        "done",
        conversation_id=conversation_id,
        turn_id=pc.turn_id,
        message_id=str(saved_message.id),
    )


async def stream_amy_turn(
    prepared: PreparedAmyTurn,
    *,
    history_service: ChatHistoryService,
    llm_service: LLMService,
    document_service: DocumentService,
    redis_client=None,
    agent_runtime=None,
):
    """SSE 生成器：先事件/提案，确认前零副作用；最终保存助手消息与 turn meta。"""
    pc = prepared
    turn_started_at = perf_counter()
    # 请求事务可能在中途 rollback 并使 ORM 实例过期；错误收口路径只用快照。
    user_id = int(pc.user.id)
    conversation_id = str(pc.conversation.id)
    user_message_id = str(pc.user_message.id)
    activity_user = SimpleNamespace(
        id=user_id,
        name=str(getattr(pc.user, "name", "") or ""),
        tenant_id=getattr(pc.user, "tenant_id", None),
    )
    inference_usage.enter(user_id=user_id, conversation_id=conversation_id)

    def _metric(
        outcome: str,
        *,
        scope: dict[str, Any] | None = None,
        trace: dict[str, Any] | None = None,
        citations: list[dict[str, Any]] | None = None,
        evidence_status: str | None = None,
        degraded: str | None = None,
        error_code: str | None = None,
        task_id: str | None = None,
    ) -> None:
        scope_item = scope or pc.scope or {}
        trace_item = trace or {}
        citations_item = citations or []
        record_metric(
            "turn",
            user_id=user_id,
            conversation_id=conversation_id,
            turn_id=pc.turn_id,
            task_id=task_id,
            intent=pc.intent,
            intent_source=pc.intent_source,
            scope_mode=scope_item.get("mode"),
            source_count=len(scope_item.get("sources") or []),
            excluded_count=len(scope_item.get("excluded") or []),
            retrieval_strategy=trace_item.get("strategy"),
            retrieval_rounds=int(trace_item.get("rounds") or 0),
            retrieval_ms=int(trace_item.get("elapsed_ms") or 0),
            retrieved_count=len(citations_item),
            cited_count=sum(1 for item in citations_item if item.get("usage") == "cited"),
            degraded=degraded or trace_item.get("degraded"),
            evidence_status=evidence_status,
            error_code=error_code,
            outcome=outcome,
            latency_ms=int((perf_counter() - turn_started_at) * 1000),
        )

    soul = pc.soul
    base_turn = {
        "turn_id": pc.turn_id,
        "route": "answer",
        "intent": pc.intent,
        "intent_source": pc.intent_source,
        "scope": _compact_scope(pc.scope),
        "memory_event_ids": list(pc.personal.get("event_ids") or []),
        "memory_retrieved_ids": list(pc.personal.get("event_ids") or []),
        "memory_injected_ids": list(pc.personal.get("event_ids") or []),
        "memory_used_ids": [],
        "memory_ids": list(pc.personal.get("memory_ids") or []),
        "memory_version": pc.personal.get("version"),
        "project_context": getattr(pc, "project_meta", {}) or {},
        "context_taint": dict(getattr(pc, "context_taint", None) or summarize_taint([])),
        "soul_version": soul.version,
        "soul_hash": soul.sha256,
        "task_policy_version": TASK_POLICY_VERSION,
        **(
            {
                "charter_revision": pc.charter.revision,
                "charter_hash": pc.charter.sha256,
            }
            if getattr(pc, "charter", None) is not None
            else {}
        ),
        **preference_snapshot(pc.user),
    }
    assistant_content = ""
    partial_box: dict[str, str] = {"content": ""}
    saved_message: Message | None = None
    meta_turn: dict[str, Any] = {**base_turn, "status": "streaming", "kind": pc.intent}

    yield sse(
        "turn_started",
        conversation_id=conversation_id,
        turn_id=pc.turn_id,
        message_id=user_message_id,
        intent=pc.intent,
        intent_source=pc.intent_source,
    )
    if pc.memory_change:
        meta_turn["memory_change"] = pc.memory_change
        yield sse("memory_change", **pc.memory_change)

    try:
        if pc.intent == "memory":
            proposal = {
                "text": strip_memory_prefix(pc.dto.message),
                "why": "来自 Amy 对话",
            }
            assistant_content = "请确认是否记住这条内容。"
            meta_turn.update(
                kind="memory_proposal", status="done", memory_proposal=proposal
            )
            yield sse("memory_proposal", **proposal)
            saved_message = await _save_assistant(
                history_service,
                pc.conversation,
                assistant_content,
                {"mode": "amy", "surface": "amy", "turn": meta_turn},
                conversation_id=conversation_id,
            )
            await activity.record_chat(
                user=activity_user,
                mode="amy",
                prompt=pc.dto.message,
                conversation_id=conversation_id,
                message_id=str(saved_message.id),
                status="done",
                extra={"intent": pc.intent, "intent_source": pc.intent_source},
            )
            _metric("memory_proposal", scope=pc.scope)
            yield sse(
                "done",
                conversation_id=conversation_id,
                turn_id=pc.turn_id,
                message_id=str(saved_message.id),
            )
            return

        if pc.intent == "task":
            result = await PaTaskService(history_service.relation_db).amy_propose_task(
                pc.user, AmyProposeIn(message=pc.dto.message)
            )
            spec = dict(result["spec"] or {})
            spec["origin"] = {
                **dict(spec.get("origin") or {}),
                "thread_id": conversation_id,
                "turn_id": pc.turn_id,
                "thread_scope": _compact_scope(pc.scope),
            }
            project = result["project"]
            assistant_content = "已准备任务提案，请确认后派发。"
            meta_turn.update(
                kind="task_proposal",
                status="done",
                task_proposal={"spec": spec, "project": project},
            )
            saved_message = await _save_assistant(
                history_service,
                pc.conversation,
                assistant_content,
                {"mode": "amy", "surface": "amy", "turn": meta_turn},
                conversation_id=conversation_id,
            )
            # 线程关联必须指向这条助手提案消息本身：前端靠它的 meta.turn.task_id
            # 在刷新后恢复已派发状态；指向用户消息会让刷新后又回到待确认卡片。
            spec["origin"]["thread_message_id"] = str(saved_message.id)
            meta_turn["task_proposal"] = {"spec": spec, "project": project}
            saved_message.meta = {**(saved_message.meta or {}), "turn": meta_turn}
            await history_service.relation_db.commit()
            yield sse("task_proposal", spec=spec, project=project)
            await activity.record_chat(
                user=activity_user,
                mode="amy",
                prompt=pc.dto.message,
                conversation_id=conversation_id,
                message_id=str(saved_message.id),
                status="done",
                extra={"intent": pc.intent, "intent_source": pc.intent_source},
            )
            _metric("task_proposal", scope=pc.scope)
            yield sse(
                "done",
                conversation_id=conversation_id,
                turn_id=pc.turn_id,
                message_id=str(saved_message.id),
            )
            return

        scope = pc.scope or {
            "mode": "auto",
            "has_kb": False,
            "sources": [],
            "available": [],
            "excluded": [],
            "reason": "no_kb",
        }
        if pc.personal.get("references"):
            yield sse(
                "memory_context",
                items=pc.personal.get("references") or [],
                event_ids=pc.personal.get("event_ids") or [],
            )
        yield sse(
            "scope",
            mode=scope["mode"],
            has_kb=bool(scope["has_kb"]),
            sources=scope.get("sources") or [],
            available=scope.get("available") or [],
            excluded=scope.get("excluded") or [],
            reason=scope.get("reason"),
        )

        citations: list[dict[str, Any]] = []
        source_texts: list[str] = []
        trace: dict[str, Any] | None = None
        evidence_status = "ok"
        evidence_reason: str | None = None
        degraded: str | None = None
        should_retrieve = should_retrieve_kb(
            pc.dto.message, pc.intent, bool(scope["has_kb"])
        )
        if should_retrieve:
            try:
                from src.user.permissions.service import PermissionService  # noqa: PLC0415

                citations, source_texts, trace, degraded = await _retrieve_kb(
                    llm_service=llm_service,
                    document_service=document_service,
                    query=pc.dto.message,
                    sources=scope.get("sources") or [],
                    relation_db=history_service.relation_db,
                    history=pc.history,
                    intent=pc.intent,
                    user_id=pc.user.id,
                    permission_service=PermissionService(history_service.relation_db),
                    deep=bool(getattr(pc, "deep", False)),
                )
            except HTTPException as exc:
                _code, detail = _public_error(exc)
                degraded = "retrieval_failed"
                evidence_status = "degraded"
                evidence_reason = detail
                trace = {
                    "queries": [pc.dto.message],
                    "rounds": 1,
                    "scope": {
                        "mode": scope["mode"],
                        "source_count": len(scope.get("sources") or []),
                        "excluded_count": len(scope.get("excluded") or []),
                    },
                    "candidates": 0,
                    "returned": 0,
                    "degraded": degraded,
                    "elapsed_ms": 0,
                }
            except Exception as exc:  # noqa: BLE001
                config_logger.warning(
                    "amy retrieval failed: %s", type(exc).__name__, exc_info=True
                )
                degraded = "retrieval_failed"
                evidence_status = "degraded"
                evidence_reason = "检索暂时不可用，已直接回答（未使用知识库依据）"
                trace = {
                    "queries": [pc.dto.message],
                    "rounds": 1,
                    "scope": {
                        "mode": scope["mode"],
                        "source_count": len(scope.get("sources") or []),
                        "excluded_count": len(scope.get("excluded") or []),
                    },
                    "candidates": 0,
                    "returned": 0,
                    "degraded": degraded,
                    "elapsed_ms": 0,
                }
        else:
            evidence_reason = (
                "direct"
                if scope["has_kb"]
                else (scope.get("reason") or "no_kb")
            )

        if asks_personal_memory(pc.dto.message) and pc.personal.get("references"):
            for ref in pc.personal.get("references") or []:
                excerpt = str(ref.get("excerpt") or "").strip()
                if not excerpt:
                    continue
                event_id = ref.get("id")
                citations.append(
                    {
                        "index": len(citations) + 1,
                        "source_type": "memory",
                        "title": f"个人记忆 · {ref.get('date') or ''}".strip(),
                        "event_id": event_id,
                        "snippet": excerpt,
                        "available": True,
                        "usage": "retrieved",
                        "trust_level": ref.get("trust_level") or "caution",
                        "tainted": bool(ref.get("tainted")),
                        "locator": {"event_id": event_id} if event_id else None,
                    }
                )
                source_texts.append(excerpt)
        if citations:
            if evidence_status == "none":
                evidence_status = "ok"
                evidence_reason = None
            yield sse("citation", data=citations, final=False)
        elif should_retrieve and evidence_status == "ok":
            evidence_status = "none"
            evidence_reason = "no_hits"

        if trace is None:
            trace = {
                "queries": [],
                "rounds": 0,
                "scope": {
                    "mode": scope["mode"],
                    "source_count": len(scope.get("sources") or []),
                    "excluded_count": len(scope.get("excluded") or []),
                },
                "candidates": 0,
                "returned": 0,
                "degraded": degraded,
                "elapsed_ms": 0,
            }
        else:
            trace["scope"] = {
                "mode": scope["mode"],
                "source_count": len(scope.get("sources") or []),
                "excluded_count": len(scope.get("excluded") or []),
            }
        trace["degraded"] = degraded

        yield sse(
            "evidence",
            status=evidence_status,
            reason=evidence_reason,
        )
        yield sse("trace_summary", **trace)

        agent_mode = getattr(pc, "agent_mode", None)
        agent_policy = getattr(pc, "agent_policy", None)
        if agent_mode == "agent" and agent_policy is not None:
            runtime = agent_runtime
            if runtime is None:
                from src.agent.runtime import AgentRuntime  # noqa: PLC0415

                runtime = AgentRuntime()
            ready, reason = await runtime.readiness(agent_policy)
            if ready:
                agent_stream = _stream_agent_turn(
                    pc,
                    history_service=history_service,
                    policy=agent_policy,
                    runtime=runtime,
                    citations=citations,
                    source_texts=source_texts,
                    evidence_status=evidence_status,
                    evidence_reason=evidence_reason,
                    trace=trace,
                    scope=scope,
                    meta_turn=meta_turn,
                    metric=_metric,
                    partial_box=partial_box,
                    model_warning=reason or "",
                )
                try:
                    async for raw in agent_stream:
                        yield raw
                finally:
                    await agent_stream.aclose()
                return
            if getattr(agent_policy, "fallback_on_unavailable", "chat_degraded") == "error":
                raise HTTPException(status_code=503, detail=f"智能体暂不可用：{reason}")
            meta_turn["agent_mode"] = "degraded"
            meta_turn["agent_reason"] = reason
            meta_turn["route"] = "chat_degraded"
            yield sse("agent_mode", mode="degraded", reason=reason)
            degraded = "agent_unavailable"
        elif agent_mode == "chat":
            meta_turn["agent_mode"] = "chat_only"
            meta_turn["route"] = "chat_only"
            yield sse("agent_mode", mode="chat_only")

        messages, prompt_meta = _build_messages(
            pc, citations, source_texts, evidence_status, evidence_reason
        )
        meta_turn.update(prompt_meta)
        task_type = TaskType.RAG if citations else TaskType.LLM
        token_seen = False
        async with inference_slot(task_type, redis_client, user_id):
            with inference_usage.scope(
                user_id=user_id, conversation_id=conversation_id
            ):
                res = llm_service.llm_model.chat(
                    messages=messages,
                    generate_config={
                        "stream": True,
                        "max_tokens": max_model_len,
                        "session_id": conversation_id,
                    },
                )
                async for chunk in aiter_sync(res):
                    choices = chunk.get("choices") or [{}]
                    first = choices[0] or {}
                    delta = first.get("delta") or {}
                    token = delta.get("content") or ""
                    if token:
                        token_seen = True
                        assistant_content += token
                        yield sse("token", content=token)
                    if first.get("finish_reason") == "stop":
                        break

        if citations:
            citations, any_cited = detect_citation_usage(assistant_content, citations)
            trace["cited"] = sum(1 for item in citations if item.get("usage") == "cited")
            trace["citation_detected"] = any_cited
            yield sse("citation", data=citations, final=True)
        if not token_seen:
            raise RuntimeError("empty model answer")

        memory_usage = _memory_usage(pc, assistant_content)
        meta_turn.update(
            kind="answer" if pc.intent == "answer" else "research",
            status="done",
            citations=citations,
            retrieval_trace_summary=trace,
            evidence_status=evidence_status,
            evidence_reason=evidence_reason,
            memory_context=pc.personal.get("references") or [],
            memory_used_ids=memory_usage["event_ids"],
            project_context=getattr(pc, "project_meta", {}) or {},
        )
        saved_message = await _save_assistant(
            history_service,
            pc.conversation,
            assistant_content,
            {"mode": "amy", "surface": "amy", "turn": meta_turn},
            conversation_id=conversation_id,
        )
        await _mark_memory_used(history_service, pc, memory_usage)
        await _schedule_memory_extract(history_service, pc, saved_message)
        await activity.record_chat(
            user=activity_user,
            mode="amy",
            prompt=pc.dto.message,
            conversation_id=conversation_id,
            message_id=str(saved_message.id),
            references=citations,
            status="done",
            extra={
                "intent": pc.intent,
                "intent_source": pc.intent_source,
                "evidence_status": evidence_status,
                "retrieval_degraded": degraded,
            },
        )
        _metric(
            "answered",
            scope=scope,
            trace=trace,
            citations=citations,
            evidence_status=evidence_status,
            degraded=degraded,
        )
        yield sse(
            "done",
            conversation_id=conversation_id,
            turn_id=pc.turn_id,
            message_id=str(saved_message.id),
        )
    except Exception as exc:  # noqa: BLE001 收口成结构化错误，保留已产生文本并落库
        code, message = _public_error(exc)
        config_logger.error(
            "amy turn failed (%s/%s): %s: %s",
            pc.intent,
            code,
            type(exc).__name__,
            exc,
            exc_info=True,
        )
        if not assistant_content and partial_box.get("content"):
            assistant_content = partial_box["content"]
        meta_turn.update(
            status="failed",
            error={"code": code, "message": message},
            citations=[],
        )
        if saved_message is None:
            try:
                saved_message = await _save_assistant(
                    history_service,
                    pc.conversation,
                    assistant_content,
                    {"mode": "amy", "surface": "amy", "turn": meta_turn},
                    status="failed",
                    conversation_id=conversation_id,
                )
            except Exception:  # noqa: BLE001 落库失败不能盖掉原始错误
                config_logger.exception("amy failed to persist error message")
        _metric("failed", scope=pc.scope, error_code=code)
        yield sse(
            "error",
            code=code,
            message=message,
            retryable=True,
            partial=bool(assistant_content),
        )
        if saved_message is not None:
            await activity.record_chat(
                user=activity_user,
                mode="amy",
                prompt=pc.dto.message,
                conversation_id=conversation_id,
                message_id=str(saved_message.id),
                status="failed",
                extra={"intent": pc.intent, "intent_source": pc.intent_source, "error": code},
            )
        yield sse(
            "done",
            conversation_id=conversation_id,
            turn_id=pc.turn_id,
            message_id=str(saved_message.id) if saved_message is not None else None,
        )
