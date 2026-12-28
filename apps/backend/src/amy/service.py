"""Amy 统一入口的 Turn 编排：意图、范围、引用、任务/记忆提案与回答流。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from json import dumps
from time import perf_counter
from typing import Any
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import select

from src.activity import service as activity
from src.attachments import (
    attachment_metadata,
    chat_user_content,
    validate_attachment_budget,
)
from src.client import TaskType
from src.chat.dto import ChatRequest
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
    memory_change: dict[str, Any] | None = None
    memory_mode: str = "auto"
    companion_id: str = "amy"
    companion_name: str = "Amy"
    companion_profile: str = ""
    project_context: str = ""
    project_meta: dict[str, Any] = field(default_factory=dict)


def sse(event_type: str, **payload) -> str:
    return f"data: {dumps({'type': event_type, **payload}, ensure_ascii=False, default=str)}\n\n"


async def _load_history(
    history_service: ChatHistoryService, conversation_id, limit: int | None = None
) -> list[dict[str, str]]:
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
    for row in reversed(rows):
        if row.role not in ("user", "assistant"):
            continue
        content = (row.content or "").strip()
        if not content:
            continue
        history.append({"role": row.role, "content": content})
    return history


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

    history = await _load_history(history_service, conversation.id)

    db = history_service.relation_db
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

    project_context_text, project_meta = "", {}
    try:
        from src.pa.project_service import amy_project_context  # noqa: PLC0415

        project_context_text, project_meta = await amy_project_context(
            db, user, dto.message, getattr(dto, "project_id", None)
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
        memory_change=memory_change,
        memory_mode=memory_mode,
        companion_id=companion_id,
        companion_name=companion_name,
        companion_profile=render_companion_profile(companion_row),
        project_context=project_context_text,
        project_meta=project_meta,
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
    conversation: Conversation,
    content: str,
    meta: dict[str, Any],
) -> Message:
    saved = await history_service.create_message(
        conversation.id, "assistant", content, meta=meta
    )
    conversation.updated_at = datetime.now(timezone.utc)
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
    return await retrieve_with_policy(
        llm_service=llm_service,
        document_service=document_service,
        relation_db=relation_db,
        relation_docs=relation_docs,
        message=query,
        history=history,
        intent=intent,
        sources=sources,
        user_id=user_id,
        permission_service=permission_service,
    )


def _build_messages(
    prepared: PreparedAmyTurn,
    citations: list[dict[str, Any]],
    source_texts: list[str],
    evidence_status: str,
    evidence_reason: str | None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    has_citations = bool(citations)
    system_prompt, prompt_meta = build_amy_system_prompt(
        prepared.soul,
        has_citations=has_citations,
        evidence_status=evidence_status,
    )
    preference_block, preference_meta = render_user_preferences(prepared.user)
    memory_pref_block, memory_pref_meta = render_memory_preferences(prepared.user)
    memory_block = wrap_memory_evidence(prepared.personal.get("prompt") or "")

    parts: list[str] = []
    if has_citations:
        parts.append(f"用户问题：{prepared.dto.message}")
    else:
        parts.append(prepared.dto.message)
    if preference_block:
        parts.append(preference_block)
    companion_profile = getattr(prepared, "companion_profile", "")
    if companion_profile:
        parts.append(companion_profile)
    if memory_pref_block:
        parts.append(memory_pref_block)
    if memory_block:
        parts.append(memory_block)
    if getattr(prepared, "project_context", ""):
        parts.append(prepared.project_context)
    if has_citations:
        blocks = []
        for idx, citation in enumerate(citations):
            text = source_texts[idx] if idx < len(source_texts) else citation.get("snippet", "")
            blocks.append(f"[{citation['index']}] 《{citation['title']}》\n{text}")
        reference_block = wrap_reference_material(blocks)
        if reference_block:
            parts.append(reference_block)
    user_text = "\n\n".join(parts)
    messages = [
        {"role": "system", "content": system_prompt},
        *prepared.history,
        {
            "role": "user",
            "content": chat_user_content(user_text, prepared.dto.attachments),
        },
    ]
    return messages, {**prompt_meta, **preference_meta, **memory_pref_meta}


async def stream_amy_turn(
    prepared: PreparedAmyTurn,
    *,
    history_service: ChatHistoryService,
    llm_service: LLMService,
    document_service: DocumentService,
    redis_client=None,
):
    """SSE 生成器：先事件/提案，确认前零副作用；最终保存助手消息与 turn meta。"""
    pc = prepared
    turn_started_at = perf_counter()
    inference_usage.enter(user_id=pc.user.id, conversation_id=str(pc.conversation.id))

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
            user_id=pc.user.id,
            conversation_id=str(pc.conversation.id),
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
        "soul_version": soul.version,
        "soul_hash": soul.sha256,
        "task_policy_version": TASK_POLICY_VERSION,
        **preference_snapshot(pc.user),
    }
    assistant_content = ""
    saved_message: Message | None = None
    meta_turn: dict[str, Any] = {**base_turn, "status": "streaming", "kind": pc.intent}

    yield sse(
        "turn_started",
        conversation_id=str(pc.conversation.id),
        turn_id=pc.turn_id,
        message_id=str(pc.user_message.id),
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
            )
            await activity.record_chat(
                user=pc.user,
                mode="amy",
                prompt=pc.dto.message,
                conversation_id=str(pc.conversation.id),
                message_id=str(saved_message.id),
                status="done",
                extra={"intent": pc.intent, "intent_source": pc.intent_source},
            )
            _metric("memory_proposal", scope=pc.scope)
            yield sse(
                "done",
                conversation_id=str(pc.conversation.id),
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
                "thread_id": str(pc.conversation.id),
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
            )
            # 线程关联必须指向这条助手提案消息本身：前端靠它的 meta.turn.task_id
            # 在刷新后恢复已派发状态；指向用户消息会让刷新后又回到待确认卡片。
            spec["origin"]["thread_message_id"] = str(saved_message.id)
            meta_turn["task_proposal"] = {"spec": spec, "project": project}
            saved_message.meta = {**(saved_message.meta or {}), "turn": meta_turn}
            await history_service.relation_db.commit()
            yield sse("task_proposal", spec=spec, project=project)
            await activity.record_chat(
                user=pc.user,
                mode="amy",
                prompt=pc.dto.message,
                conversation_id=str(pc.conversation.id),
                message_id=str(saved_message.id),
                status="done",
                extra={"intent": pc.intent, "intent_source": pc.intent_source},
            )
            _metric("task_proposal", scope=pc.scope)
            yield sse(
                "done",
                conversation_id=str(pc.conversation.id),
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

        messages, prompt_meta = _build_messages(
            pc, citations, source_texts, evidence_status, evidence_reason
        )
        meta_turn.update(prompt_meta)
        task_type = TaskType.RAG if citations else TaskType.LLM
        token_seen = False
        async with inference_slot(task_type, redis_client, pc.user.id):
            with inference_usage.scope(
                user_id=pc.user.id, conversation_id=str(pc.conversation.id)
            ):
                res = llm_service.llm_model.chat(
                    messages=messages,
                    generate_config={
                        "stream": True,
                        "max_tokens": max_model_len,
                        "session_id": str(pc.conversation.id),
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

        meta_turn.update(
            kind="answer" if pc.intent == "answer" else "research",
            status="done",
            citations=citations,
            retrieval_trace_summary=trace,
            evidence_status=evidence_status,
            evidence_reason=evidence_reason,
            memory_context=pc.personal.get("references") or [],
            project_context=getattr(pc, "project_meta", {}) or {},
        )
        saved_message = await _save_assistant(
            history_service,
            pc.conversation,
            assistant_content,
            {"mode": "amy", "surface": "amy", "turn": meta_turn},
        )
        await _schedule_memory_extract(history_service, pc, saved_message)
        await activity.record_chat(
            user=pc.user,
            mode="amy",
            prompt=pc.dto.message,
            conversation_id=str(pc.conversation.id),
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
            conversation_id=str(pc.conversation.id),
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
                user=pc.user,
                mode="amy",
                prompt=pc.dto.message,
                conversation_id=str(pc.conversation.id),
                message_id=str(saved_message.id),
                status="failed",
                extra={"intent": pc.intent, "intent_source": pc.intent_source, "error": code},
            )
        yield sse(
            "done",
            conversation_id=str(pc.conversation.id),
            turn_id=pc.turn_id,
            message_id=str(saved_message.id) if saved_message is not None else None,
        )
