from typing import Any, Literal, Optional
from uuid import UUID

import anyio
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.activity.service import ActivityService
from src.attachments import (AttachmentIn, MAX_ATTACHMENTS,
                              validate_attachment_budget)
from src.client import get_embedding_model, get_milvus_service, get_relation_db
from src.llm.service import get_llm_service
from src.vector.documents.service import get_document_service as get_vector_document_service
from src.middleware.logger import config_logger
from src.middleware.tags import ControllerTag
from src.models import (
    Artifact,
    BuildRun,
    BuildSession,
    BuildWorkspace,
    PaProjectState,
    User,
)
from src.personal.service import PersonalService
from src.user.auth.service import get_current_user, is_admin
from src.user.preferences import render_memory_preferences
from src.user.quota import enforce_user_quota

from . import (build_models, files, gateway, jobs_bridge, kb_import,
               live, local_refs)
from . import context as build_context_service
from .dsh import EngineSupervisor, get_supervisor
from .notify import interaction_timeout_seconds, local_notify_enabled
from .service import BuildService

route_build = APIRouter(prefix="/build", tags=[ControllerTag.build])


def get_build_service(relation_db: AsyncSession = Depends(get_relation_db)) -> BuildService:
    return BuildService(relation_db)


class SessionCreateIn(BaseModel):
    title: str = Field("", max_length=200)
    kind: str = Field("build", pattern="^(build|creator)$")
    workspace_id: Optional[str] = Field(None, max_length=64)
    model: Optional[str] = Field(None, max_length=100)
    reasoning_effort: Optional[str] = Field(None, max_length=32)
    variant: Optional[str] = Field(None, max_length=32)


class SessionModelIn(BaseModel):
    model: Optional[str] = Field(None, max_length=100)
    reasoning_effort: Optional[str] = Field(None, max_length=32)
    variant: Optional[str] = Field(None, max_length=32)


class SessionPatchIn(BaseModel):
    title: Optional[str] = Field(None, max_length=200)
    pinned: Optional[bool] = None
    archived: Optional[bool] = None


class JobKillIn(BaseModel):
    reason: str = Field("用户请求结束后台任务", max_length=200)


class GitCommitIn(BaseModel):
    message: str = Field(..., min_length=1, max_length=2000)
    confirm: bool = False


class CommandIn(BaseModel):
    command: str = Field(..., min_length=1, max_length=4000)


class KbListIn(BaseModel):
    database_name: Optional[str] = Field(None, max_length=200)
    collection_name: Optional[str] = Field(None, max_length=200)


class KbSearchIn(BaseModel):
    database_name: str = Field(..., max_length=200)
    collection_name: str = Field(..., max_length=200)
    query: str = Field(..., min_length=1, max_length=2000)
    limit: int = Field(5, ge=1, le=20)


class KbImportIn(BaseModel):
    artifact_id: str = Field(..., min_length=1, max_length=64)
    database_name: str = Field(..., max_length=200)
    collection_name: str = Field(..., max_length=200)
    confirm: bool = False


class LocalRootIn(BaseModel):
    path: str = Field(..., min_length=1, max_length=1024)


class ArtifactImportIn(BaseModel):
    database_name: str = Field(..., max_length=200)
    collection_name: str = Field(..., max_length=200)
    confirm: bool = False


class ArtifactRestoreIn(BaseModel):
    version_id: Optional[str] = Field(None, max_length=64)
    confirm: bool = False


class WorkspaceCreateIn(BaseModel):
    name: str = Field("", max_length=120)
    path: Optional[str] = Field(None, max_length=1024)
    slug: Optional[str] = Field(None, max_length=120)


class WorkspacePatchIn(BaseModel):
    name: Optional[str] = Field(None, max_length=120)
    capabilities: Optional[dict] = None
    archived: Optional[bool] = None
    confirm: bool = False


class SessionCapabilitiesIn(BaseModel):
    capabilities: dict
    confirm: bool = False


class PromptIn(BaseModel):
    text: str = Field("", max_length=40000)
    attachments: list[AttachmentIn] = Field(
        default_factory=list, max_length=MAX_ATTACHMENTS
    )
    mode: str = Field("queue", pattern="^(queue|steer)$")
    context_refs: list[dict] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def _needs_content(self):
        if not self.text.strip() and not self.attachments:
            raise ValueError("消息或附件至少要有一个")
        return self


class InteractionRespondIn(BaseModel):
    response: dict


class BuildStreamIn(BaseModel):
    session_id: str = Field(..., min_length=1, max_length=64)
    text: str = Field("", max_length=8000)
    reasoning: str = Field("", max_length=8000)
    run_id: Optional[str] = Field(None, max_length=64)


class BuildProjectUpdateIn(BaseModel):
    kind: Literal["note", "open_loop", "next_step", "decision", "constraint"]
    text: str = Field(..., min_length=1, max_length=4000)
    task_id: Optional[str] = Field(None, max_length=64)


@route_build.get("/status", summary="[Build] 引擎状态")
async def build_status(
    user: User = Depends(get_current_user),
    supervisor: EngineSupervisor = Depends(get_supervisor),
):
    data = await supervisor.status()
    if not is_admin(user):
        for key in (
            "runtime",
            "home",
            "bundle_dir",
            "gateway",
            "llm_model",
            "active_runtimes",
        ):
            data.pop(key, None)
    data["interaction_timeout_seconds"] = interaction_timeout_seconds()
    data["local_notify"] = local_notify_enabled()
    return data


@route_build.post("/bootstrap", summary="[Build] 初始化 dsh profiles 与 bundle")
async def build_bootstrap(
    user: User = Depends(get_current_user),
    supervisor: EngineSupervisor = Depends(get_supervisor),
):
    if not is_admin(user):
        raise HTTPException(status_code=403, detail="仅管理员可初始化构建引擎")
    try:
        await supervisor.ensure_profiles()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=503, detail=f"初始化失败：{exc}")
    return await supervisor.status()


@route_build.get("/project-roots", summary="[Build] 当前租户下我允许的项目根")
async def build_project_roots(
    user: User = Depends(get_current_user),
    relation_db: AsyncSession = Depends(get_relation_db),
):
    from . import lock, root_policy  # noqa: PLC0415

    roots = await root_policy.allowed_roots_for_db(relation_db, user)
    return {
        "roots": [str(p) for p in roots],
        "server_roots": [str(p) for p in lock.server_shared_roots()],
        "assets": [str(p) for p in lock.asset_roots()],
    }


@route_build.post("/folders/pick", summary="[Build] 打开宿主文件夹选择器（无路径手填）")
async def build_folder_pick(
    _user: User = Depends(get_current_user),
):
    from . import folders  # noqa: PLC0415

    try:
        return await folders.pick_folder_native()
    except folders.PickerBusy as exc:
        raise HTTPException(status_code=409, detail="目录选择器已打开，请先完成当前选择") from exc
    except folders.PickerUnavailable as exc:
        raise HTTPException(status_code=501, detail="当前环境无法打开系统文件夹选择器，请使用目录浏览器") from exc
    except folders.PickerTimeout as exc:
        raise HTTPException(status_code=408, detail="目录选择超时，请重试或使用目录浏览器") from exc
    except folders.PickerFailed as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@route_build.get("/folders/browse", summary="[Build] 允许根内的只读目录浏览器")
async def build_folder_browse(
    path: str = Query("", max_length=1024),
    scope: str = Query("user", pattern="^(user|server)$"),
    user: User = Depends(get_current_user),
    relation_db: AsyncSession = Depends(get_relation_db),
):
    from . import folders, lock, root_policy  # noqa: PLC0415

    if scope == "server":
        roots = list(lock.server_shared_roots())
    else:
        roots = list(await root_policy.allowed_roots_for_db(relation_db, user))
    return folders.browse_directories(roots, path)


@route_build.get("/local-roots", summary="[Build] 我授权的只读本地资料夹")
async def build_local_roots(
    user: User = Depends(get_current_user),
    relation_db: AsyncSession = Depends(get_relation_db),
):
    service = local_refs.LocalReferenceService(relation_db)
    return {"roots": await service.list_roots(user)}


@route_build.post("/local-roots", summary="[Build] 授权一个只读本地文件夹")
async def build_local_root_add(
    body: LocalRootIn,
    user: User = Depends(get_current_user),
    relation_db: AsyncSession = Depends(get_relation_db),
):
    service = local_refs.LocalReferenceService(relation_db)
    return await service.add_root(user, body.path)


@route_build.delete("/local-roots/{root_id}", summary="[Build] 撤销本地资料夹授权")
async def build_local_root_revoke(
    root_id: str,
    user: User = Depends(get_current_user),
    relation_db: AsyncSession = Depends(get_relation_db),
):
    service = local_refs.LocalReferenceService(relation_db)
    return await service.revoke_root(user, root_id)


@route_build.get("/local-roots/{root_id}/entries", summary="[Build] 按需列出授权文件夹一层条目")
async def build_local_root_entries(
    root_id: str,
    path: str = Query("", max_length=1024),
    q: str = Query("", max_length=100),
    user: User = Depends(get_current_user),
    relation_db: AsyncSession = Depends(get_relation_db),
):
    service = local_refs.LocalReferenceService(relation_db)
    return await service.list_entries(user, root_id, path=path, q=q)


@route_build.get("/workspaces", summary="[Build] 我的构建项目")
async def build_workspaces(
    include_archived: bool = Query(False),
    user: User = Depends(get_current_user),
    service: BuildService = Depends(get_build_service),
):
    await service.ensure_workspace(user)
    return await service.list_workspaces(user, include_archived=include_archived)


@route_build.post("/workspaces", summary="[Build] 新建/绑定构建项目")
async def build_workspace_create(
    body: WorkspaceCreateIn,
    user: User = Depends(get_current_user),
    service: BuildService = Depends(get_build_service),
):
    row = await service.create_workspace(
        user, name=body.name, path=body.path, slug=body.slug
    )
    return service.serialize_workspace(row)


@route_build.patch("/workspaces/{workspace_id}", summary="[Build] 修改项目名称/能力")
async def build_workspace_patch(
    workspace_id: str,
    body: WorkspacePatchIn,
    user: User = Depends(get_current_user),
    service: BuildService = Depends(get_build_service),
    supervisor: EngineSupervisor = Depends(get_supervisor),
):
    row = await service.update_workspace(
        user,
        workspace_id,
        name=body.name,
        capabilities_raw=body.capabilities,
        archived=body.archived,
        confirm=body.confirm,
    )
    restarted = 0
    if body.capabilities is not None:
        restarted = await supervisor.restart_workspace_sessions(workspace_id)
    data = service.serialize_workspace(row)
    data["restarted_sessions"] = restarted
    return data


@route_build.delete("/workspaces/{workspace_id}", summary="[Build] 永久删除项目（需二次确认）")
async def build_workspace_delete(
    workspace_id: str,
    confirm: bool = Query(False),
    delete_files: bool = Query(False),
    user: User = Depends(get_current_user),
    service: BuildService = Depends(get_build_service),
    supervisor: EngineSupervisor = Depends(get_supervisor),
):
    if confirm is not True:
        raise HTTPException(status_code=422, detail="删除项目需要 confirm=true 二次确认")
    session_ids = await service.workspace_session_ids(user, workspace_id)
    for sid in session_ids:
        await supervisor.drop_session(user, sid)
    return await service.delete_workspace(
        user, workspace_id, confirm=confirm, delete_files=delete_files
    )


@route_build.get("/models", summary="[Build] 可选 Build 模型与推理强度（来自 build 绑定与 fallback）")
async def build_models_list(
    user: User = Depends(get_current_user),
    relation_db: AsyncSession = Depends(get_relation_db),
):
    return await build_models.list_build_models(relation_db)


@route_build.get("/sessions", summary="[Build] 我的构建会话（搜索/归档/分页）")
async def build_sessions(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    workspace_id: Optional[str] = Query(None, max_length=64),
    q: Optional[str] = Query(None, max_length=200),
    archived: bool = Query(False),
    pinned: Optional[bool] = Query(None),
    user: User = Depends(get_current_user),
    service: BuildService = Depends(get_build_service),
):
    return await service.list_sessions(
        user,
        limit=limit,
        offset=offset,
        workspace_id=workspace_id,
        q=q,
        archived=archived,
        pinned=pinned,
    )


@route_build.post("/sessions", summary="[Build] 新建构建会话")
async def build_session_create(
    body: SessionCreateIn,
    user: User = Depends(get_current_user),
    service: BuildService = Depends(get_build_service),
):
    if body.kind == "creator" and not is_admin(user):
        raise HTTPException(status_code=403, detail="Creator 会话仅管理员可用")
    row = await service.create_session(
        user,
        title=body.title,
        kind=body.kind,
        workspace_id=body.workspace_id,
        model=body.model,
        reasoning_effort=body.reasoning_effort,
        variant=body.variant,
    )
    return service.serialize_session(row)


@route_build.patch(
    "/sessions/{session_id}",
    summary="[Build] 重命名/置顶/归档构建会话",
)
async def build_session_patch(
    session_id: str,
    body: SessionPatchIn,
    user: User = Depends(get_current_user),
    service: BuildService = Depends(get_build_service),
):
    if body.title is None and body.pinned is None and body.archived is None:
        raise HTTPException(status_code=422, detail="至少需要提供 title、pinned 或 archived")
    row = await service.update_session(
        user,
        session_id,
        title=body.title,
        pinned=body.pinned,
        archived=body.archived,
    )
    return service.serialize_session(row)


@route_build.patch(
    "/sessions/{session_id}/model",
    summary="[Build] 切换会话模型/变体/推理强度（持久化并重置空闲 runtime）",
)
async def build_session_model(
    session_id: str,
    body: SessionModelIn,
    user: User = Depends(get_current_user),
    service: BuildService = Depends(get_build_service),
    supervisor: EngineSupervisor = Depends(get_supervisor),
):
    if body.model is None and body.reasoning_effort is None and body.variant is None:
        raise HTTPException(
            status_code=422, detail="至少需要提供 model、variant 或 reasoning_effort"
        )
    row, changed = await service.update_session_model(
        user,
        session_id,
        model=body.model,
        reasoning_effort=body.reasoning_effort,
        variant=body.variant,
    )
    restarted = await supervisor.reset_session_runtime(session_id) if changed else False
    data = service.serialize_session(row)
    data["restarted"] = restarted
    return data


@route_build.patch(
    "/sessions/{session_id}/capabilities",
    summary="[Build] 修改会话能力覆盖（需确认并重启 runtime）",
)
async def build_session_capabilities(
    session_id: str,
    body: SessionCapabilitiesIn,
    user: User = Depends(get_current_user),
    service: BuildService = Depends(get_build_service),
    supervisor: EngineSupervisor = Depends(get_supervisor),
):
    row = await service.update_session_capabilities(
        user, session_id, body.capabilities, confirm=body.confirm
    )
    restarted = await supervisor.restart_session_runtime(session_id)
    data = service.serialize_session(row)
    data["restarted"] = restarted
    return data


@route_build.delete("/sessions/{session_id}", summary="[Build] 删除构建会话")
async def build_session_delete(
    session_id: str,
    user: User = Depends(get_current_user),
    service: BuildService = Depends(get_build_service),
    supervisor: EngineSupervisor = Depends(get_supervisor),
):
    await service.get_session(user, session_id)
    # 先收掉进程与等待中的审批，再删库；否则删完行还留着一个活 runtime。
    await supervisor.drop_session(user, session_id)
    await service.delete_session(user, session_id)
    return {"ok": True}


@route_build.get("/sessions/{session_id}", summary="[Build] 会话详情")
async def build_session_detail(
    session_id: str,
    before_seq: Optional[int] = Query(None, ge=1),
    after_seq: Optional[int] = Query(None, ge=0),
    limit: int = Query(100, ge=1, le=500),
    user: User = Depends(get_current_user),
    service: BuildService = Depends(get_build_service),
):
    return await service.detail(
        user,
        session_id,
        before_seq=before_seq,
        after_seq=after_seq,
        limit=limit,
    )


@route_build.get("/sessions/{session_id}/live", summary="[Build] 会话流式增量")
async def build_session_live(
    session_id: str,
    user: User = Depends(get_current_user),
    service: BuildService = Depends(get_build_service),
):
    await service.get_session(user, session_id)
    return live.snapshot(session_id)


@route_build.post("/stream", summary="[Build] 流式回调（runtime token 鉴权）")
async def build_stream(
    body: BuildStreamIn,
    request: Request,
):
    raw = request.headers.get("authorization") or ""
    token = raw[7:].strip() if raw.lower().startswith("bearer ") else None
    grant = await gateway.authorize_grant(
        token, audience="build.runtime", required_scopes=("build:stream",)
    )
    if grant is None or not grant.session_id:
        raise HTTPException(status_code=401, detail="构建流 token 无效")
    if grant.session_id != body.session_id:
        raise HTTPException(status_code=403, detail="构建流 token 与会话不匹配")
    live.append(
        body.session_id,
        text=body.text,
        reasoning=body.reasoning,
        run_id=body.run_id,
    )
    return {"ok": True}


@route_build.get("/sessions/{session_id}/events", summary="[Build] 会话事件分页/增量")
async def build_session_events(
    session_id: str,
    before_seq: Optional[int] = Query(None, ge=1),
    after_seq: Optional[int] = Query(None, ge=0),
    limit: int = Query(100, ge=1, le=500),
    user: User = Depends(get_current_user),
    service: BuildService = Depends(get_build_service),
):
    return await service.events(
        user,
        session_id,
        before_seq=before_seq,
        after_seq=after_seq,
        limit=limit,
    )


@route_build.post("/sessions/{session_id}/messages", summary="[Build] 发送构建提示")
async def build_session_message(
    session_id: str,
    body: PromptIn,
    user: User = Depends(get_current_user),
    service: BuildService = Depends(get_build_service),
    supervisor: EngineSupervisor = Depends(get_supervisor),
):
    # 先做所有权与存在性检查，再启动 runtime。
    # 活跃 run 上限不在这里 count-then-act：占位在 BuildService.reserve_run() 的
    # DB 事务内完成，否则并发跨会话请求会同时看到旧计数而超发。
    await service.get_session(user, session_id)
    validate_attachment_budget(body.attachments)
    await enforce_user_quota(service.relation_db, user)
    text = body.text.strip() or "请阅读附件"
    context_refs = None
    context_text = ""
    if body.context_refs:
        if getattr(service, "relation_db", None) is None:
            raise HTTPException(status_code=503, detail="当前无法解析上下文引用")
        resolved = await build_context_service.ContextResolver(service.relation_db).resolve(
            user, body.context_refs
        )
        context_refs = resolved["refs"]
        context_text = resolved["text"]
    try:
        result = await supervisor.start_turn(
            user,
            session_id,
            text,
            body.attachments,
            mode=body.mode,
            **(
                {"context_refs": context_refs, "context_text": context_text}
                if context_refs
                else {}
            ),
        )
    except RuntimeError as exc:
        message = str(exc)
        status = 409 if "正在运行" in message else 503
        raise HTTPException(status_code=status, detail=message)
    return result


@route_build.post("/sessions/{session_id}/command", summary="[Build] 执行原生命令（/compact /plan /goal）")
async def build_session_command(
    session_id: str,
    body: CommandIn,
    user: User = Depends(get_current_user),
    service: BuildService = Depends(get_build_service),
    supervisor: EngineSupervisor = Depends(get_supervisor),
):
    await service.get_session(user, session_id)
    try:
        return await supervisor.run_command(user, session_id, body.command)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except RuntimeError as exc:
        message = str(exc)
        raise HTTPException(
            status_code=409 if "正在运行" in message else 503, detail=message
        )


@route_build.post("/sessions/{session_id}/continue", summary="[Build] 从 interrupted 显式继续")
async def build_session_continue(
    session_id: str,
    user: User = Depends(get_current_user),
    service: BuildService = Depends(get_build_service),
    supervisor: EngineSupervisor = Depends(get_supervisor),
):
    await service.get_session(user, session_id)
    try:
        return await supervisor.continue_session(user, session_id)
    except RuntimeError as exc:
        message = str(exc)
        raise HTTPException(status_code=409 if "继续" in message or "运行" in message else 503, detail=message)


@route_build.post("/sessions/{session_id}/cancel", summary="[Build] 取消当前运行")
async def build_session_cancel(
    session_id: str,
    user: User = Depends(get_current_user),
    service: BuildService = Depends(get_build_service),
    supervisor: EngineSupervisor = Depends(get_supervisor),
):
    await service.get_session(user, session_id)
    return await supervisor.cancel_session(user, session_id)


@route_build.post(
    "/sessions/{session_id}/interactions/{interaction_id}/respond",
    summary="[Build] 回答审批或提问",
)
async def build_interaction_respond(
    session_id: str,
    interaction_id: str,
    body: InteractionRespondIn,
    user: User = Depends(get_current_user),
    supervisor: EngineSupervisor = Depends(get_supervisor),
):
    try:
        return await supervisor.respond_interaction(
            user, session_id, interaction_id, body.response
        )
    except HTTPException:
        raise
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@route_build.get("/sessions/{session_id}/artifacts", summary="[Build] 会话产物")
async def build_session_artifacts(
    session_id: str,
    user: User = Depends(get_current_user),
    service: BuildService = Depends(get_build_service),
):
    return await service.artifacts(user, session_id)


@route_build.get(
    "/sessions/{session_id}/artifacts/{artifact_id}/versions",
    summary="[Build] 产物的历史版本快照列表",
)
async def build_artifact_versions(
    session_id: str,
    artifact_id: str,
    user: User = Depends(get_current_user),
    service: BuildService = Depends(get_build_service),
):
    return await service.artifact_versions(user, session_id, artifact_id)


@route_build.post(
    "/sessions/{session_id}/artifacts/{artifact_id}/restore",
    summary="[Build] 恢复产物版本（先存当前快照，需 confirm）",
)
async def build_artifact_restore(
    session_id: str,
    artifact_id: str,
    body: ArtifactRestoreIn,
    user: User = Depends(get_current_user),
    service: BuildService = Depends(get_build_service),
):
    return await service.restore_artifact(
        user,
        session_id,
        artifact_id,
        version_id=body.version_id,
        confirm=body.confirm,
    )


@route_build.delete(
    "/sessions/{session_id}/artifacts/{artifact_id}",
    summary="[Build] 彻底删除回收站产物（需 confirm，清快照）",
)
async def build_artifact_purge(
    session_id: str,
    artifact_id: str,
    confirm: bool = Query(default=False),
    user: User = Depends(get_current_user),
    service: BuildService = Depends(get_build_service),
):
    return await service.purge_artifact(
        user, session_id, artifact_id, confirm=confirm
    )


@route_build.post(
    "/sessions/{session_id}/artifacts/{artifact_id}/reveal",
    summary="[Build] 在 Finder 中显示产物（macOS 本机）",
)
async def build_artifact_reveal(
    session_id: str,
    artifact_id: str,
    user: User = Depends(get_current_user),
    service: BuildService = Depends(get_build_service),
    relation_db: AsyncSession = Depends(get_relation_db),
):
    session = await service.get_session(user, session_id)
    try:
        aid = UUID(str(artifact_id))
    except ValueError:
        raise HTTPException(
            status_code=404, detail="产物不存在：artifact_id 必须是合法 UUID"
        )
    artifact = await relation_db.get(Artifact, aid)
    if artifact is None or artifact.session_id != session.id or artifact.user_id != user.id:
        raise HTTPException(status_code=404, detail="产物不存在")
    workspace = await service.get_workspace(user, str(session.workspace_id))
    try:
        return await anyio.to_thread.run_sync(
            files.reveal_in_finder, workspace, artifact.path
        )
    except files.WorkspaceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail)


@route_build.post(
    "/sessions/{session_id}/jobs/{job_id}/kill",
    summary="[Build] 结束后台 job（经 session 内 out-of-tree 插件执行）",
)
async def build_job_kill(
    session_id: str,
    job_id: str,
    body: JobKillIn,
    user: User = Depends(get_current_user),
    service: BuildService = Depends(get_build_service),
    supervisor: EngineSupervisor = Depends(get_supervisor),
):
    session = await service.get_session(user, session_id)
    if not supervisor.has_active_runtime(str(session.id)):
        raise HTTPException(status_code=409, detail="该会话当前没有运行中的 runtime，无法结束后台任务")
    owner = await service.running_job_owner(session.id, job_id)
    if owner is None:
        raise HTTPException(status_code=409, detail="后台任务不存在或已经结束")
    await jobs_bridge.get_jobs_bridge().enqueue(
        str(session.id),
        {
            "action": "kill",
            "jobId": job_id,
            "owner": owner,
            "reason": body.reason,
        },
    )
    return {"ok": True, "queued": True, "job_id": job_id}


@route_build.get(
    "/sessions/{session_id}/jobs/control",
    summary="[Build] 后台 job 控制长轮询（session runtime token 鉴权）",
)
async def build_jobs_control(
    session_id: str,
    request: Request,
):
    raw = request.headers.get("authorization") or ""
    token = raw[7:].strip() if raw.lower().startswith("bearer ") else None
    grant = await gateway.authorize_grant(
        token, audience="build.runtime", required_scopes=("build:jobs",)
    )
    if grant is None or not grant.session_id:
        raise HTTPException(status_code=401, detail="构建会话 token 无效")
    if grant.session_id != session_id:
        raise HTTPException(status_code=403, detail="构建会话 token 与会话不匹配")
    command = await jobs_bridge.get_jobs_bridge().wait_command(session_id, timeout=20.0)
    return {"command": command}


@route_build.get(
    "/workspaces/{workspace_id}/files/tree",
    summary="[Build] 项目文件树（项目根内）",
)
async def build_workspace_files_tree(
    workspace_id: str,
    path: str = Query("", max_length=1024),
    user: User = Depends(get_current_user),
    service: BuildService = Depends(get_build_service),
):
    workspace = await service.get_workspace(user, workspace_id)
    try:
        return await anyio.to_thread.run_sync(files.read_tree, workspace, path)
    except files.WorkspaceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail)


@route_build.get(
    "/workspaces/{workspace_id}/files/content",
    summary="[Build] 项目文件内容（大小/二进制保护）",
)
async def build_workspace_file_content(
    workspace_id: str,
    path: str = Query(..., max_length=1024),
    user: User = Depends(get_current_user),
    service: BuildService = Depends(get_build_service),
):
    workspace = await service.get_workspace(user, workspace_id)
    try:
        return await anyio.to_thread.run_sync(files.read_content, workspace, path)
    except files.WorkspaceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail)


@route_build.get(
    "/workspaces/{workspace_id}/files/raw",
    summary="[Build] 项目文件原始字节（仅图片/PDF 预览）",
)
async def build_workspace_file_raw(
    workspace_id: str,
    path: str = Query(..., max_length=1024),
    user: User = Depends(get_current_user),
    service: BuildService = Depends(get_build_service),
):
    workspace = await service.get_workspace(user, workspace_id)
    try:
        payload = await anyio.to_thread.run_sync(files.read_raw, workspace, path)
    except files.WorkspaceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail)
    return Response(
        content=payload["content"],
        media_type=payload["media_type"],
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": "inline",
        },
    )


@route_build.post(
    "/workspaces/{workspace_id}/files/reveal",
    summary="[Build] 在 Finder 中显示项目文件或打开目录（macOS 本机）",
)
async def build_workspace_file_reveal(
    workspace_id: str,
    path: str = Query("", max_length=1024),
    user: User = Depends(get_current_user),
    service: BuildService = Depends(get_build_service),
):
    workspace = await service.get_workspace(user, workspace_id, permission="manage")
    try:
        return await anyio.to_thread.run_sync(files.reveal_in_finder, workspace, path)
    except files.WorkspaceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail)


@route_build.get(
    "/workspaces/{workspace_id}/git/status",
    summary="[Build] Git 状态/分支/日志",
)
async def build_workspace_git_status(
    workspace_id: str,
    user: User = Depends(get_current_user),
    service: BuildService = Depends(get_build_service),
):
    workspace = await service.get_workspace(user, workspace_id)
    try:
        return await anyio.to_thread.run_sync(files.git_status, workspace)
    except files.WorkspaceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail)


@route_build.get(
    "/workspaces/{workspace_id}/git/diff",
    summary="[Build] 文件/项目 diff（相对 HEAD 或缓存区）",
)
async def build_workspace_git_diff(
    workspace_id: str,
    path: Optional[str] = Query(None, max_length=1024),
    base: str = Query("HEAD", max_length=80),
    user: User = Depends(get_current_user),
    service: BuildService = Depends(get_build_service),
):
    workspace = await service.get_workspace(user, workspace_id)
    try:
        return await anyio.to_thread.run_sync(files.git_diff, workspace, path, base)
    except files.WorkspaceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail)


@route_build.post(
    "/workspaces/{workspace_id}/git/commit",
    summary="[Build] 确认提交项目变更",
)
async def build_workspace_git_commit(
    workspace_id: str,
    body: GitCommitIn,
    user: User = Depends(get_current_user),
    service: BuildService = Depends(get_build_service),
):
    workspace = await service.get_workspace(user, workspace_id, permission="write")
    try:
        result = await anyio.to_thread.run_sync(
            files.git_commit, workspace, body.message, confirm=body.confirm
        )
    except files.WorkspaceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail)
    return result


@route_build.get("/refs/candidates", summary="[Build] @ 引用候选（KB 与产物，限权限）")
async def build_ref_candidates(
    workspace_id: Optional[str] = Query(None, max_length=64),
    q: str = Query("", max_length=200),
    user: User = Depends(get_current_user),
    relation_db: AsyncSession = Depends(get_relation_db),
):
    return await build_context_service.list_ref_candidates(
        relation_db, user, workspace_id=workspace_id, q=q
    )


@route_build.post(
    "/sessions/{session_id}/artifacts/{artifact_id}/import-kb",
    summary="[Build] 显式把产物导入知识库（确认/权限/去重/审计）",
)
async def build_artifact_import_kb(
    session_id: str,
    artifact_id: str,
    body: ArtifactImportIn,
    user: User = Depends(get_current_user),
    service: BuildService = Depends(get_build_service),
    relation_db: AsyncSession = Depends(get_relation_db),
    embedding_model: Any = Depends(get_embedding_model),
    milvus: Any = Depends(get_milvus_service),
):
    session = await service.get_session(user, session_id)
    try:
        aid = UUID(str(artifact_id))
    except ValueError:
        raise HTTPException(
            status_code=404, detail="产物不存在：artifact_id 必须是合法 UUID"
        )
    artifact = await relation_db.get(Artifact, aid)
    if artifact is None or artifact.session_id != session.id or artifact.user_id != user.id:
        raise HTTPException(status_code=404, detail="产物不存在")
    workspace = await service.get_workspace(user, str(session.workspace_id))
    return await kb_import.import_artifact_to_kb(
        relation_db,
        user,
        artifact=artifact,
        workspace=workspace,
        database_name=body.database_name,
        collection_name=body.collection_name,
        confirm=body.confirm,
        embedding_model=embedding_model,
        milvus=milvus,
    )


@route_build.post(
    "/sessions/{session_id}/artifacts/{artifact_id}/import-kb-jobs",
    summary="[Build] 提交异步产物导入知识库任务",
)
async def build_artifact_import_kb_job(
    session_id: str,
    artifact_id: str,
    body: ArtifactImportIn,
    user: User = Depends(get_current_user),
    service: BuildService = Depends(get_build_service),
    relation_db: AsyncSession = Depends(get_relation_db),
):
    from src.models import Collection, Database
    from src.relation.documents.ingest_jobs import create_job, job_dict
    from src.user.permissions.service import PermissionService

    if body.confirm is not True:
        raise HTTPException(status_code=422, detail="导入知识库需要用户确认")
    session = await service.get_session(user, session_id)
    try:
        aid = UUID(str(artifact_id))
    except ValueError:
        raise HTTPException(status_code=404, detail="产物不存在")
    artifact = await relation_db.get(Artifact, aid)
    if artifact is None or artifact.session_id != session.id or artifact.user_id != user.id:
        raise HTTPException(status_code=404, detail="产物不存在")
    if getattr(artifact, "deleted_at", None) is not None:
        raise HTTPException(status_code=404, detail="产物已移入回收站，请先恢复")
    workspace = await service.get_workspace(user, str(session.workspace_id))
    perm = PermissionService(relation_db)
    await perm.require_write_database(user.id, body.database_name)
    row = (
        await relation_db.execute(
            select(Collection, Database)
            .join(Database, Database.id == Collection.database_id)
            .where(Collection.name == body.collection_name)
        )
    ).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Collection not found")
    collection, database_row = row
    if database_row.name != body.database_name:
        raise HTTPException(
            status_code=409,
            detail=f"集合 {body.collection_name} 属于知识库 {database_row.name}",
        )
    await perm.require_write_source(user.id, body.database_name, body.collection_name)
    job = await create_job(
        relation_db,
        collection_id=collection.id,
        user_id=user.id,
        tenant_id=database_row.tenant_id,
        job_type="import",
        payload={
            "artifact_id": str(artifact.id),
            "database_name": body.database_name,
            "collection_name": body.collection_name,
            "user_id": user.id,
            "workspace_id": str(workspace.id),
        },
        filename=artifact.title or artifact.path,
    )
    return job_dict(job)


def _grant_token(request: Request) -> Optional[str]:
    raw = request.headers.get("authorization") or ""
    return raw[7:].strip() if raw.lower().startswith("bearer ") else None


async def _grant_user(request: Request, relation_db: AsyncSession) -> tuple[Any, User]:
    grant = await gateway.authorize_grant(
        _grant_token(request),
        audience="build.runtime",
        required_scopes=("build:tools",),
        db=relation_db,
    )
    if grant is None or not grant.user_id:
        raise HTTPException(status_code=401, detail="构建 token 无效")
    user = await relation_db.get(User, grant.user_id)
    if user is None or not user.is_active:
        raise HTTPException(status_code=403, detail="构建账号不可用")
    from src.user.auth.service import bind_grant_tenant  # noqa: PLC0415

    await bind_grant_tenant(relation_db, user, grant.tenant_id)
    return grant, user


@route_build.post("/tools/kb_list", summary="[Build] KB 只读列表工具（runtime token）")
async def build_tool_kb_list(
    body: KbListIn,
    request: Request,
    relation_db: AsyncSession = Depends(get_relation_db),
):
    _grant, user = await _grant_user(request, relation_db)
    return await build_context_service.kb_list(
        relation_db,
        user,
        database_name=body.database_name,
        collection_name=body.collection_name,
    )


@route_build.post("/tools/kb_search", summary="[Build] KB 只读检索工具（runtime token）")
async def build_tool_kb_search(
    body: KbSearchIn,
    request: Request,
    relation_db: AsyncSession = Depends(get_relation_db),
    llm_service=Depends(get_llm_service),
    vector_document_service=Depends(get_vector_document_service),
):
    _grant, user = await _grant_user(request, relation_db)
    return await build_context_service.kb_search(
        relation_db,
        user,
        database_name=body.database_name,
        collection_name=body.collection_name,
        query=body.query,
        limit=body.limit,
        llm_service=llm_service,
        vector_document_service=vector_document_service,
    )


@route_build.post("/tools/kb_import", summary="[Build] KB 显式导入工具（runtime token）")
async def build_tool_kb_import(
    body: KbImportIn,
    request: Request,
    relation_db: AsyncSession = Depends(get_relation_db),
    embedding_model: Any = Depends(get_embedding_model),
    milvus: Any = Depends(get_milvus_service),
):
    _grant, user = await _grant_user(request, relation_db)
    try:
        aid = UUID(str(body.artifact_id))
    except ValueError:
        raise HTTPException(
            status_code=404,
            detail="产物不存在：artifact_id 必须是产物列表里的 UUID，不是文件名或路径",
        )
    artifact = await relation_db.get(Artifact, aid)
    if artifact is None or artifact.user_id != user.id:
        raise HTTPException(status_code=404, detail="产物不存在")
    workspace = await relation_db.get(BuildWorkspace, artifact.workspace_id)
    if workspace is None:
        raise HTTPException(status_code=404, detail="产物所属项目不存在")
    return await kb_import.import_artifact_to_kb(
        relation_db,
        user,
        artifact=artifact,
        workspace=workspace,
        database_name=body.database_name,
        collection_name=body.collection_name,
        confirm=body.confirm,
        embedding_model=embedding_model,
        milvus=milvus,
    )


async def _project_grant_context(
    request: Request, relation_db: AsyncSession
) -> tuple[Any, User, BuildSession, BuildWorkspace]:
    raw = request.headers.get("authorization") or ""
    token = raw[7:].strip() if raw.lower().startswith("bearer ") else None
    grant = await gateway.authorize_grant(
        token,
        audience="build.runtime",
        db=relation_db,
    )
    if grant is None or not grant.user_id or not grant.session_id:
        raise HTTPException(status_code=401, detail="构建 token 无效")
    from src.capability.service import scope_allowed  # noqa: PLC0415

    if not scope_allowed(grant.scopes or (), "build:project"):
        raise HTTPException(status_code=403, detail="构建 token 缺少项目权限：build:project")
    user = await relation_db.get(User, grant.user_id)
    if user is None or not user.is_active:
        raise HTTPException(status_code=403, detail="构建账号不可用")
    try:
        sid = UUID(str(grant.session_id))
    except ValueError as exc:
        raise HTTPException(status_code=401, detail="构建会话 id 不合法") from exc
    session = await relation_db.get(BuildSession, sid)
    if session is None or int(session.user_id) != int(grant.user_id):
        raise HTTPException(status_code=404, detail="构建会话不存在")
    if getattr(session, "kind", "build") == "creator":
        raise HTTPException(status_code=403, detail="Creator 会话不能读写项目状态")
    workspace = await relation_db.get(BuildWorkspace, session.workspace_id)
    if workspace is None:
        raise HTTPException(status_code=404, detail="项目不存在")
    if getattr(grant, "workspace_id", None) and str(grant.workspace_id) != str(workspace.id):
        raise HTTPException(status_code=403, detail="token 不属于该项目")
    try:
        from src.build import workspace_access  # noqa: PLC0415

        if not await workspace_access.workspace_allowed(
            relation_db, user, workspace, "read"
        ):
            raise HTTPException(status_code=404, detail="项目不存在")
    except HTTPException:
        raise
    except Exception:  # noqa: BLE001
        pass
    return grant, user, session, workspace


@route_build.get("/project-state", summary="[Build] dsh 工具读取项目状态（runtime token）")
async def build_project_state(
    request: Request,
    section: str = Query("all"),
    relation_db: AsyncSession = Depends(get_relation_db),
):
    grant, user, session, workspace = await _project_grant_context(request, relation_db)
    from src.pa import project_context, project_state  # noqa: PLC0415
    from src.models import PaProjectLog  # noqa: PLC0415

    state_row = await relation_db.get(PaProjectState, workspace.id)
    state_out = project_state.serialize_state(state_row, workspace.id)
    candidates = await project_state.pending_candidates(relation_db, workspace.id)
    checkpoint_logs = (
        await relation_db.execute(
            select(PaProjectLog)
            .where(
                PaProjectLog.workspace_id == workspace.id,
                PaProjectLog.kind == "checkpoint",
            )
            .order_by(PaProjectLog.id.desc())
            .limit(5)
        )
    ).scalars().all()
    brief = ""
    if section in ("all", "brief"):
        brief_result = await project_context.build_project_brief(
            relation_db, workspace.id, workspace=workspace
        )
        brief = str(brief_result.get("text") or "")
    payload: dict[str, Any] = {
        "workspace": {"id": str(workspace.id), "name": workspace.name},
        "session_id": str(session.id),
        "section": section,
        "revision": int(state_row.revision) if state_row is not None else 0,
    }
    if section in ("all", "brief"):
        payload["brief"] = brief
    if section in ("all", "state", "brief"):
        payload["state"] = state_out["state"]
    if section in ("all", "candidates"):
        payload["candidates"] = [project_state.serialize_log(row) for row in candidates]
    if section in ("all", "checkpoints"):
        payload["checkpoints"] = [
            project_state.serialize_log(row) for row in checkpoint_logs
        ]
    return payload


@route_build.post("/project-update", summary="[Build] dsh 工具提交项目状态更新（runtime token）")
async def build_project_update(
    body: BuildProjectUpdateIn,
    request: Request,
    relation_db: AsyncSession = Depends(get_relation_db),
):
    grant, user, session, workspace = await _project_grant_context(request, relation_db)
    from src.pa import project_state  # noqa: PLC0415
    from src.models import PaTask  # noqa: PLC0415

    task = None
    if body.task_id:
        try:
            task_uuid = UUID(body.task_id)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail="任务不存在") from exc
        task = await relation_db.get(PaTask, task_uuid)
        if (
            task is None
            or task.user_id != user.id
            or (
                task.session_id != session.id
                and task.build_session_id != session.id
            )
        ):
            raise HTTPException(status_code=404, detail="任务不存在")
    text = body.text.strip()
    if not text:
        raise HTTPException(status_code=422, detail="text 不能为空")
    status = "candidate" if body.kind in ("decision", "constraint") else "applied"
    latest_run_id = (
        await relation_db.execute(
            select(BuildRun.id)
            .where(BuildRun.session_id == session.id)
            .order_by(BuildRun.started_at.desc(), BuildRun.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    row, state_row = await project_state.append_project_log(
        relation_db,
        workspace_id=workspace.id,
        user_id=user.id,
        tenant_id=getattr(user, "tenant_id", None),
        session_id=session.id,
        run_id=latest_run_id,
        task_id=task.id if task is not None else None,
        kind=body.kind,
        status=status,
        summary=text,
        payload={"text": text},
        source={
            "workspace_id": str(workspace.id),
            "session_id": str(session.id),
            "run_id": str(latest_run_id) if latest_run_id else None,
            "via": "ametrine_project_update",
        },
        actor="agent",
        updated_by=user.id,
    )
    return {
        "status": status,
        "log_id": int(row.id),
        "state_revision": int(state_row.revision) if state_row is not None else 0,
        "kind": body.kind,
    }


@route_build.get("/context", summary="[Build] 构建 runtime 上下文（token 鉴权）")
async def build_context(
    request: Request,
    section: str = Query("all"),
    relation_db: AsyncSession = Depends(get_relation_db),
):
    """给 dsh 里的 `ametrine-context` 工具用：用构建 runtime 的短期 token 取当前用户上下文。"""
    raw = request.headers.get("authorization") or ""
    token = raw[7:].strip() if raw.lower().startswith("bearer ") else None
    grant = await gateway.authorize_grant(
        token, audience="build.runtime", required_scopes=("build:context",), db=relation_db
    )
    if grant is None:
        raise HTTPException(status_code=401, detail="构建 token 无效")
    user = await relation_db.get(User, grant.user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="用户不存在")
    if not user.is_active:
        raise HTTPException(status_code=403, detail="账号已停用")
    personal = await PersonalService(relation_db).context_for(user, companion_id=None)
    activity_items = await ActivityService(relation_db).list(user, limit=15)
    out: dict[str, Any] = {"user": user.name}
    if section in ("all", "brief", "now"):
        memory_block, memory_meta = render_memory_preferences(user)
        context_text = personal.get("prompt") or ""
        if memory_block:
            remaining = max(0, 8000 - len(memory_block) - 2)
            context_text = (
                f"{context_text[:remaining].rstrip()}\n\n{memory_block}".strip()
                if context_text
                else memory_block
            )
        out["personal_context"] = context_text[:8000]
        out["personal_events"] = personal.get("event_ids") or []
        out["memory_preferences"] = memory_meta
    if section in ("all", "activity"):
        out["recent_activity"] = [
            {
                "kind": item["kind"],
                "summary": item["summary"],
                "at": item["occurred_at"],
            }
            for item in activity_items
        ]
    if section in ("all", "project"):
        try:
            from src.pa import project_context  # noqa: PLC0415
            from src.models import BuildSession as _BuildSession  # noqa: PLC0415
            from src.models import BuildWorkspace as _BuildWorkspace  # noqa: PLC0415

            session = (
                await relation_db.get(_BuildSession, UUID(str(grant.session_id)))
                if grant.session_id
                else None
            )
            workspace = (
                await relation_db.get(_BuildWorkspace, session.workspace_id)
                if session is not None
                else None
            )
            if (
                session is not None
                and workspace is not None
                and session.user_id == user.id
                and getattr(session, "kind", "build") != "creator"
            ):
                brief = await project_context.build_project_brief(
                    relation_db, workspace.id, workspace=workspace
                )
                out["project_context"] = brief.get("text") or ""
                out["project_state"] = {
                    "workspace_id": str(workspace.id),
                    "name": workspace.name,
                    "revision": int(brief.get("revision") or 0),
                }
        except Exception as exc:  # noqa: BLE001 项目上下文失败不拖垮通用 context
            config_logger.warning("build context project section failed: %s", exc)
    if grant.session_id:
        out["session_id"] = grant.session_id
    return out
