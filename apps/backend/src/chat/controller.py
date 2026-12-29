from json import dumps, loads

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession
from src.activity import service as activity
from src.attachments import (attachment_metadata, chat_user_content,
                              extract_attachment, validate_attachment_budget)
from src.client import TaskType, get_redis, get_relation_db
from src.config import max_model_len
from src.llm.prompt import (
    compose_user_context,
    system_prompt_llm,
    system_prompt_rag,
    with_user_context,
    wrap_memory_evidence,
)
from src.llm.service import LLMService, get_llm_service
from src.inference import usage as inference_usage
from src.agent.runtime import AgentRuntime, get_agent_runtime
from src.amy.agent_runtime import answer_amy_interaction
from src.amy.dto import SoulPreviewIn, SoulRollbackIn, SoulVersionIn
from src.amy.metrics import record_metric
from src.pa.dto import AttentionRespondIn
from src.amy.scope import resolve_scope
from src.amy.service import prepare_amy_turn, stream_amy_turn
from src.amy.soul_service import AmySoulService
from src.llm.streaming import aiter_sync, inference_slot, public_stream_error
from src.middleware.logger import config_logger
from src.middleware.tags import ControllerTag
from src.user.auth.service import get_admin_user, get_current_user
from src.user.permissions import PermissionService, get_permission_service
from src.user.preferences import render_user_preferences
from src.personal.service import PersonalService, get_personal_service
from src.user.quota import enforce_quota
from src.vector.documents.service import DocumentService, get_document_service

from .dto import ChatRequest, ChatResponse, AmyMetricIn
from .history import ChatHistoryService, get_chat_history_service

route_chat = APIRouter(prefix="/chat", tags=[ControllerTag.chat])


@route_chat.post("/attachments", summary="[Chat] 上传并提取附件文本")
async def chat_attachment(
    file: UploadFile = File(...),
    current_user=Depends(get_current_user),
):
    return await extract_attachment(file)


@route_chat.get("/amy/scope", summary="[Amy] 解析当前用户可读知识库自动范围")
async def amy_scope(
    current_user=Depends(get_current_user),
    history_service: ChatHistoryService = Depends(get_chat_history_service),
    perm_service: PermissionService = Depends(get_permission_service),
):
    return await resolve_scope(
        current_user, history_service.relation_db, perm_service, mode="off"
    )


def get_amy_soul_service(
    relation_db: AsyncSession = Depends(get_relation_db),
) -> AmySoulService:
    return AmySoulService(relation_db)


@route_chat.get("/amy/soul", summary="[Amy] 只读当前系统级 SOUL 与版本历史")
async def amy_soul(
    _current_user=Depends(get_current_user),
    service: AmySoulService = Depends(get_amy_soul_service),
):
    return await service.view()


@route_chat.post("/amy/soul/preview", summary="[Amy] 预览 SOUL 变更 diff（管理员）")
async def amy_soul_preview(
    body: SoulPreviewIn,
    _admin=Depends(get_admin_user),
    service: AmySoulService = Depends(get_amy_soul_service),
):
    return await service.preview(body.content)


@route_chat.post("/amy/soul", summary="[Amy] 发布新的 SOUL 不可变版本（管理员）")
async def amy_soul_create(
    body: SoulVersionIn,
    admin=Depends(get_admin_user),
    service: AmySoulService = Depends(get_amy_soul_service),
):
    return await service.create_version(
        admin, content=body.content, note=body.note, base_version=body.base_version
    )


@route_chat.post("/amy/soul/rollback", summary="[Amy] 回滚 SOUL 为追加新版本（管理员）")
async def amy_soul_rollback(
    body: SoulRollbackIn,
    admin=Depends(get_admin_user),
    service: AmySoulService = Depends(get_amy_soul_service),
):
    return await service.rollback(
        admin,
        target_version=body.version,
        base_version=body.base_version,
        note=body.note,
    )


@route_chat.post(
    "/amy/interactions/{interaction_id}/respond",
    summary="[Amy] 回答当前线程绑定会话的审批/提问",
)
async def amy_respond_interaction(
    interaction_id: str,
    body: AttentionRespondIn,
    current_user=Depends(get_current_user),
    history_service: ChatHistoryService = Depends(get_chat_history_service),
    runtime: AgentRuntime = Depends(get_agent_runtime),
):
    return await answer_amy_interaction(
        history_service.relation_db,
        current_user,
        interaction_id,
        body,
        runtime=runtime,
    )


@route_chat.post("/amy/metrics", summary="[Amy] 记录 Turn 级本地交互指标（不含正文）")
async def amy_metric(
    dto: AmyMetricIn,
    current_user=Depends(get_current_user),
):
    record_metric(
        dto.event,
        user_id=current_user.id,
        conversation_id=dto.conversation_id,
        turn_id=dto.turn_id,
        task_id=dto.task_id,
        intent=dto.intent,
        index=dto.index,
        detail=dto.detail,
    )
    return {"ok": True}


def _error_event(exc: Exception) -> str:
    """流式失败时给客户端的一句话，完整堆栈只进 ametrine.log。

    原来这里是 `message=str(exc)`，而异常文本会经 SSE 落到浏览器界面上：
    psycopg / httpx / transformers 的报错里常见连接串、绝对路径与模型目录。
    类型名留着是有意为之——它足够让人判断「是模型没装还是数据库断了」，而不泄露地址。
    """
    config_logger.error(
        "chat stream failed: %s: %s", type(exc).__name__, exc, exc_info=True
    )
    public = public_stream_error(exc)
    if public:
        return _event("error", message=public)
    return _event("error", message=f"生成中断：{type(exc).__name__}")


def _event(event_type: str, **payload):
    data = {"type": event_type, **payload}
    return f"data: {dumps(data, ensure_ascii=False)}\n\n"


def _chunk_content(chunk: dict) -> str:
    delta = chunk["choices"][0].get("delta") or {}
    return delta.get("content") or ""


async def _stream_llm(
    dto: ChatRequest,
    service: LLMService,
    user_context: str = "",
    redis_client=None,
    user_id=None,
):
    try:
        inference_usage.enter(
            user_id=user_id, conversation_id=getattr(dto, "conversation_id", None)
        )
        messages = [
            {"role": "system", "content": system_prompt_llm},
            *dto.chat_history,
            {
                "role": "user",
                "content": chat_user_content(
                    with_user_context(dto.message, user_context), dto.attachments
                ),
            },
        ]
        # 名额覆盖整个消费循环（这条路径原本就是对的）；换成 inference_slot 是为了
        # 让「全局并发 + 单用户并发」只有一份实现，而不是两条路由各写一套语义。
        async with inference_slot(TaskType.LLM, redis_client, user_id):
            with inference_usage.scope(
                user_id=user_id, conversation_id=getattr(dto, "conversation_id", None)
            ):
                res = service.llm_model.chat(
                    messages=messages,
                    generate_config={
                        "stream": True,
                        "max_tokens": max_model_len,
                        "session_id": getattr(dto, "conversation_id", None),
                    },
                )
                async for chunk in aiter_sync(res):
                    content = _chunk_content(chunk)
                    if content:
                        yield _event("token", content=content)
                    if chunk["choices"][0].get("finish_reason") == "stop":
                        break
        yield _event("done", conversation_id=dto.conversation_id)
    except Exception as exc:
        yield _error_event(exc)


async def _stream_rag(
    dto: ChatRequest,
    document_service: DocumentService,
    service: LLMService,
    user_context: str = "",
    redis_client=None,
    user_id=None,
    perm_service: PermissionService | None = None,
):
    try:
        inference_usage.enter(
            user_id=user_id, conversation_id=getattr(dto, "conversation_id", None)
        )
        rag = dto.rag
        database_name = rag.database_name if rag else "default"
        collection_name = rag.collection_name if rag else "default"
        filter_expr = None
        if perm_service is not None and user_id is not None:
            from src.vector.documents.acl import build_source_filters  # noqa: PLC0415

            filters = await build_source_filters(
                perm_service, user_id, [(database_name, collection_name)]
            )
            filter_expr = filters.get((database_name, collection_name))
        context = await document_service.document_query_service(
            database_name=database_name,
            collection_name=collection_name,
            data=dto.message,
            limit=30,
            filter_expr=filter_expr,
        )
        if perm_service is not None and user_id is not None:
            context = await perm_service.filter_chunk_hits(
                user_id, context, nested_entity=True
            )
        output = await service.rerank(
            question=dto.message,
            context=context,
            collection_name=collection_name,
        )
        prompt = service.create_user_prompt(question=dto.message, context=output)
        references = await service.parse_references(output)
        yield _event("reference", data=references)

        messages = [
            {"role": "system", "content": system_prompt_rag},
            *dto.chat_history,
            {
                "role": "user",
                "content": chat_user_content(
                    with_user_context(prompt, user_context), dto.attachments
                ),
            },
        ]
        async with inference_slot(TaskType.RAG, redis_client, user_id):
            with inference_usage.scope(
                user_id=user_id, conversation_id=getattr(dto, "conversation_id", None)
            ):
                res = service.llm_model.chat(
                    messages=messages,
                    generate_config={
                        "stream": True,
                        "max_tokens": max_model_len,
                        "session_id": getattr(dto, "conversation_id", None),
                    },
                )
                async for chunk in aiter_sync(res):
                    content = _chunk_content(chunk)
                    if content:
                        yield _event("token", content=content)
                    if chunk["choices"][0].get("finish_reason") == "stop":
                        break
        yield _event("done", conversation_id=dto.conversation_id)
    except Exception as exc:
        yield _error_event(exc)





async def _collect_stream(stream):
    content = ""
    references = []
    async for raw in stream:
        if not raw.startswith("data: "):
            continue
        event = raw.removeprefix("data: ").strip()
        payload = loads(event)
        if payload["type"] == "token":
            content += payload.get("content", "")
        elif payload["type"] in ("reference", "citation"):
            references = payload.get("data", [])
        elif payload["type"] == "error":
            raise RuntimeError(payload.get("message", "Chat stream failed"))
    return ChatResponse(content=content, references=references)


async def _persisting_stream(
    stream,
    history_service: ChatHistoryService,
    dto: ChatRequest,
    conversation_id,
    personal_ids: list[str] | None = None,
    user=None,
):
    content = ""
    references = None
    failed = False
    async for raw in stream:
        if raw.startswith("data: "):
            payload = loads(raw.removeprefix("data: ").strip())
            if payload["type"] == "token":
                content += payload.get("content", "")
            elif payload["type"] == "reference":
                # RAG 的引用现在才真正落库。以前这条路径只写 {"mode": ...}，
                # 于是「有依据的回答」在服务器上一律退化成一段无从核对的文本。
                references = payload.get("data") or []
            elif payload["type"] == "error":
                failed = True
            elif payload["type"] == "tool_call":
                tool_data = payload.get("data") or {}
                await history_service.create_tool_call(
                    conversation_id=conversation_id,
                    tool_name=tool_data.get("tool"),
                    tool_input=tool_data.get("tool_input"),
                    meta={"raw": tool_data},
                )
        yield raw

    saved = None
    if content or failed:
        meta = {"mode": dto.mode}
        if references is not None:
            meta["references"] = references
        if personal_ids:
            meta["personal_event_ids"] = personal_ids
        saved = await history_service.create_message(
            conversation_id=conversation_id,
            role="assistant",
            content=content,
            # 只有这里明确知道的失败才传；其余交给服务端按引用是否为空推导
            status="failed" if failed else None,
            meta=meta,
        )
    await activity.record_chat(
        user=user,
        mode=dto.mode,
        prompt=dto.message,
        conversation_id=str(conversation_id),
        message_id=str(saved.id) if saved is not None else None,
        references=references or [],
        status="failed" if failed else ("done" if content else "empty"),
    )


@route_chat.post("", summary="[Chat] 统一对话入口")
async def chat(
    dto: ChatRequest,
    # 鉴权依赖要排在模型依赖前面：FastAPI 按签名顺序解析，
    # 而 get_llm_service → get_rerank_model 会去打 Xinference，本机没模型时直接抛 500，
    # 于是「没登录」的请求看到的是 500 而不是 401（实测就是这样）。
    # enforce_quota 自带 current_user 依赖，放最前同时满足「先鉴权」和「先限流」。
    # 这条路由原先完全没有配额：到限额的人换个入口就能继续烧算力。
    _quota=Depends(enforce_quota),
    current_user=Depends(get_current_user),
    llm_service: LLMService = Depends(get_llm_service),
    document_service: DocumentService = Depends(get_document_service),
    history_service: ChatHistoryService = Depends(get_chat_history_service),
    perm_service: PermissionService = Depends(get_permission_service),
    personal_service: PersonalService = Depends(get_personal_service),
    redis_client=Depends(get_redis),
):
    # 库级读权限要在任何写入之前判：/api/llm/rag 早就有 require_read_database，
    # 而这条统一入口没有 —— 任何登录用户都能拿它查任意知识库，
    # 并且被拒时连会话与用户消息都已经落库了。
    if dto.mode == "rag":
        rag = dto.rag
        await perm_service.require_read_source(
            current_user.id,
            rag.database_name if rag else "default",
            rag.collection_name if rag else "default",
        )

    # Amy 统一入口：单一 composer/Turn 编排（意图/范围/引用/提案），旧 mode 分支保持兼容。
    if dto.surface == "amy":
        prepared = await prepare_amy_turn(
            user=current_user,
            dto=dto,
            history_service=history_service,
            perm_service=perm_service,
            personal_service=personal_service,
        )
        return StreamingResponse(
            stream_amy_turn(
                prepared,
                history_service=history_service,
                llm_service=llm_service,
                document_service=document_service,
                redis_client=redis_client,
            ),
            media_type="text/event-stream",
        )

    validate_attachment_budget(dto.attachments)
    personal = await personal_service.context_for(current_user)
    preference_block, _ = render_user_preferences(current_user)
    user_context = compose_user_context(
        preferences=preference_block,
        memory=wrap_memory_evidence(personal["prompt"]),
    )

    try:
        conversation = await history_service.ensure_conversation(
            conversation_id=dto.conversation_id,
            mode=dto.mode,
            title=dto.message[:40],
            user_id=current_user.id,
        )
    except PermissionError:
        # 报了一个属于别人的 conversation_id：拒不写入，也不回显对方内容
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="该会话不属于当前用户"
        )
    dto.conversation_id = str(conversation.id)
    await history_service.create_message(
        conversation_id=conversation.id,
        role="user",
        content=dto.message,
        meta={
            "mode": dto.mode,
            **({"attachments": attachment_metadata(dto.attachments)} if dto.attachments else {}),
        },
    )

    # 只认「库里这个账号写好的偏好」。请求体里的 system_prompt 字段已从 DTO 删除：
    # 让请求方随意覆盖系统提示，等于把 RAG 的引用约束交给调用方关掉。
    if dto.mode == "rag":
        stream = _stream_rag(
            dto,
            document_service=document_service,
            service=llm_service,
            user_context=user_context,
            redis_client=redis_client,
            user_id=current_user.id,
            perm_service=perm_service,
        )
    else:
        stream = _stream_llm(
            dto,
            service=llm_service,
            user_context=user_context,
            redis_client=redis_client,
            user_id=current_user.id,
        )

    if not dto.options.stream:
        response = await _collect_stream(stream)
        response.conversation_id = str(conversation.id)
        meta = {"mode": dto.mode}
        if dto.mode == "rag":
            meta["references"] = response.references
        saved = await history_service.create_message(
            conversation_id=conversation.id,
            role="assistant",
            content=response.content,
            meta=meta,
        )
        await activity.record_chat(
            user=current_user,
            mode=dto.mode,
            prompt=dto.message,
            conversation_id=str(conversation.id),
            message_id=str(saved.id),
            references=response.references,
        )
        return response

    return StreamingResponse(
        content=_persisting_stream(
            stream=stream,
            history_service=history_service,
            dto=dto,
            conversation_id=conversation.id,
            personal_ids=personal["event_ids"],
            user=current_user,
        ),
        media_type="text/event-stream",
        status_code=200,
    )
