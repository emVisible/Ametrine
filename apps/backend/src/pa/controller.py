from __future__ import annotations

from typing import Any, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.build import gateway
from src.build.dsh import EngineSupervisor, get_supervisor
from src.client import get_relation_db
from src.middleware.tags import ControllerTag
from src.models import BuildRun, BuildSession, PaTask, User
from src.user.auth.service import get_current_user

from .delivery import list_presets
from .dto import (
    AttentionRespondIn,
    AttentionToolIn,
    ContextReadIn,
    EvidenceIn,
    AmyMemoryIn,
    AmyProposeIn,
    PolicyIn,
    ProjectBriefSettingsIn,
    ProjectEntryIn,
    ProjectMemoryPromoteIn,
    ProjectMessageIn,
    ProjectPrimarySessionIn,
    ProjectResolveIn,
    ProjectReviewIn,
    PromptPreviewIn,
    PromptRollbackIn,
    PromptVersionIn,
    SourceIn,
    TaskControlIn,
    TaskInputIn,
    TaskReportIn,
    TaskSpecIn,
    TaskTemplateIn,
    TaskTemplatePatchIn,
    UnderstandingCreateIn,
    UnderstandingReasonIn,
    UnderstandingSupersedeIn,
)
from .proactive import PaSourceService
from .project_service import PaProjectService
from .understanding_service import UnderstandingService
from .service import PaTaskService, resolve_active_task

route_pa = APIRouter(prefix="/pa", tags=[ControllerTag.agent])


def get_pa_service(relation_db: AsyncSession = Depends(get_relation_db)) -> PaTaskService:
    return PaTaskService(relation_db)


def get_pa_project_service(relation_db: AsyncSession = Depends(get_relation_db)) -> PaProjectService:
    return PaProjectService(relation_db)


def get_pa_understanding_service(
    relation_db: AsyncSession = Depends(get_relation_db),
) -> UnderstandingService:
    return UnderstandingService(relation_db)


@route_pa.get("/projects", summary="[PA] 项目列表与最近同步摘要")
async def pa_list_projects(
    user: User = Depends(get_current_user),
    service: PaProjectService = Depends(get_pa_project_service),
):
    return await service.list_projects(user)


@route_pa.get("/projects/{workspace_id}", summary="[PA] 项目详情：状态/会话/检查点/任务")
async def pa_get_project(
    workspace_id: str,
    user: User = Depends(get_current_user),
    service: PaProjectService = Depends(get_pa_project_service),
):
    return await service.get_project(user, workspace_id)


@route_pa.get(
    "/projects/{workspace_id}/sessions/{session_id}/checkpoints",
    summary="[PA] 会话检查点分页",
)
async def pa_session_checkpoints(
    workspace_id: str,
    session_id: str,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    user: User = Depends(get_current_user),
    service: PaProjectService = Depends(get_pa_project_service),
):
    return await service.list_session_checkpoints(
        user, workspace_id, session_id, limit=limit, offset=offset
    )


@route_pa.get("/projects/{workspace_id}/state", summary="[PA] 项目状态投影与候选")
async def pa_project_state(
    workspace_id: str,
    user: User = Depends(get_current_user),
    service: PaProjectService = Depends(get_pa_project_service),
):
    return await service.state(user, workspace_id)


@route_pa.get(
    "/projects/{workspace_id}/understandings",
    summary="[PA] 项目理解簇列表（默认 active+fresh）",
)
async def pa_project_understanding_list(
    workspace_id: str,
    scope_type: Optional[str] = Query(None, max_length=20),
    scope_value: Optional[str] = Query(None, max_length=200),
    kind: Optional[str] = Query(None, max_length=24),
    q: str = Query("", max_length=200),
    include_stale: bool = Query(False),
    include_candidates: bool = Query(False),
    limit: int = Query(100, ge=1, le=200),
    user: User = Depends(get_current_user),
    service: UnderstandingService = Depends(get_pa_understanding_service),
):
    return await service.list_claims(
        user,
        workspace_id,
        scope_type=scope_type,
        scope_value=scope_value,
        kind=kind,
        q=q,
        include_stale=include_stale,
        include_candidates=include_candidates,
        limit=limit,
    )


@route_pa.post(
    "/projects/{workspace_id}/understandings",
    summary="[PA] 手工新增项目理解 claim（active，带证据/依赖哈希）",
)
async def pa_project_understanding_create(
    workspace_id: str,
    body: UnderstandingCreateIn,
    user: User = Depends(get_current_user),
    service: UnderstandingService = Depends(get_pa_understanding_service),
):
    return await service.create_manual(
        user,
        workspace_id,
        kind=body.kind,
        text=body.text,
        scope=body.scope,
        evidence=body.evidence,
        verification=body.verification,
    )


@route_pa.post(
    "/projects/{workspace_id}/understandings/distill",
    summary="[PA] 入队项目理解蒸馏候选任务（opt-in 预算，只产候选）",
)
async def pa_project_understanding_distill(
    workspace_id: str,
    user: User = Depends(get_current_user),
    service: UnderstandingService = Depends(get_pa_understanding_service),
):
    from .understanding_distill import enqueue_understanding_distill  # noqa: PLC0415

    workspace = await service._workspace(user, workspace_id, "write")
    job = await enqueue_understanding_distill(
        service.db, workspace=workspace, user_id=user.id, reason="manual"
    )
    return {"job_id": str(job.id), "kind": job.kind, "status": job.status}


@route_pa.post(
    "/projects/{workspace_id}/understandings/{claim_id}/confirm",
    summary="[PA] 确认项目理解候选（candidate → active）",
)
async def pa_project_understanding_confirm(
    workspace_id: str,
    claim_id: str,
    user: User = Depends(get_current_user),
    service: UnderstandingService = Depends(get_pa_understanding_service),
):
    return await service.confirm(user, workspace_id, claim_id)


@route_pa.post(
    "/projects/{workspace_id}/understandings/{claim_id}/reject",
    summary="[PA] 拒绝项目理解候选",
)
async def pa_project_understanding_reject(
    workspace_id: str,
    claim_id: str,
    body: Optional[UnderstandingReasonIn] = None,
    user: User = Depends(get_current_user),
    service: UnderstandingService = Depends(get_pa_understanding_service),
):
    return await service.reject(
        user,
        workspace_id,
        claim_id,
        reason=(body.reason if body and body.reason else ""),
    )


@route_pa.post(
    "/projects/{workspace_id}/understandings/{claim_id}/supersede",
    summary="[PA] 替代项目理解（旧 claim superseded，新 claim active）",
)
async def pa_project_understanding_supersede(
    workspace_id: str,
    claim_id: str,
    body: UnderstandingSupersedeIn,
    user: User = Depends(get_current_user),
    service: UnderstandingService = Depends(get_pa_understanding_service),
):
    return await service.supersede(
        user,
        workspace_id,
        claim_id,
        text=body.text,
        kind=body.kind,
        scope=body.scope,
        evidence=body.evidence,
        verification=body.verification,
    )


@route_pa.post(
    "/projects/{workspace_id}/understandings/{claim_id}/retract",
    summary="[PA] 撤回项目理解（active → retracted）",
)
async def pa_project_understanding_retract(
    workspace_id: str,
    claim_id: str,
    body: Optional[UnderstandingReasonIn] = None,
    user: User = Depends(get_current_user),
    service: UnderstandingService = Depends(get_pa_understanding_service),
):
    return await service.retract(
        user,
        workspace_id,
        claim_id,
        reason=(body.reason if body and body.reason else ""),
    )


@route_pa.post(
    "/projects/{workspace_id}/understandings/{claim_id}/verify",
    summary="[PA] 重新验证项目理解依赖并标记 verified",
)
async def pa_project_understanding_verify(
    workspace_id: str,
    claim_id: str,
    user: User = Depends(get_current_user),
    service: UnderstandingService = Depends(get_pa_understanding_service),
):
    return await service.verify(user, workspace_id, claim_id)


@route_pa.post("/projects/{workspace_id}/entries", summary="[PA] 追加项目笔记/决策/约束/未决项/下一步")
async def pa_project_add_entry(
    workspace_id: str,
    body: ProjectEntryIn,
    user: User = Depends(get_current_user),
    service: PaProjectService = Depends(get_pa_project_service),
):
    return await service.add_entry(
        user, workspace_id, kind=body.kind, text=body.text, status=body.status
    )


@route_pa.post("/projects/{workspace_id}/log/{log_id}/confirm", summary="[PA] 确认项目候选条目")
async def pa_project_confirm_log(
    workspace_id: str,
    log_id: int,
    body: Optional[ProjectResolveIn] = None,
    user: User = Depends(get_current_user),
    service: PaProjectService = Depends(get_pa_project_service),
):
    return await service.resolve_log(
        user, workspace_id, log_id, action="confirm", text=body.text if body else None
    )


@route_pa.post("/projects/{workspace_id}/log/{log_id}/reject", summary="[PA] 拒绝项目候选条目")
async def pa_project_reject_log(
    workspace_id: str,
    log_id: int,
    user: User = Depends(get_current_user),
    service: PaProjectService = Depends(get_pa_project_service),
):
    return await service.resolve_log(user, workspace_id, log_id, action="reject")


@route_pa.post("/projects/{workspace_id}/rebuild", summary="[PA] 从项目日志重建状态投影")
async def pa_project_rebuild(
    workspace_id: str,
    user: User = Depends(get_current_user),
    service: PaProjectService = Depends(get_pa_project_service),
):
    return await service.rebuild(user, workspace_id)


@route_pa.put(
    "/projects/{workspace_id}/primary-session",
    summary="[PA] 设置项目主会话（持续工作默认派发目标）",
)
async def pa_set_primary_session(
    workspace_id: str,
    body: ProjectPrimarySessionIn,
    user: User = Depends(get_current_user),
    service: PaProjectService = Depends(get_pa_project_service),
):
    return await service.set_primary_session(user, workspace_id, body.session_id)


@route_pa.post(
    "/projects/{workspace_id}/messages",
    summary="[PA] 给项目主会话（或指定会话）发送消息",
)
async def pa_project_send_message(
    workspace_id: str,
    body: ProjectMessageIn,
    user: User = Depends(get_current_user),
    service: PaProjectService = Depends(get_pa_project_service),
    supervisor: EngineSupervisor = Depends(get_supervisor),
):
    return await service.send_project_message(
        user,
        workspace_id,
        text=body.text,
        session_id=body.session_id,
        mode=body.mode,
        supervisor=supervisor,
    )


@route_pa.get(
    "/projects/{workspace_id}/brief-preview",
    summary="[PA] 预览将带入 Build 的项目 brief",
)
async def pa_project_brief_preview(
    workspace_id: str,
    user: User = Depends(get_current_user),
    service: PaProjectService = Depends(get_pa_project_service),
):
    return await service.brief_preview(user, workspace_id)


@route_pa.put(
    "/projects/{workspace_id}/brief-settings",
    summary="[PA] 设置项目 brief 注入开关",
)
async def pa_project_brief_settings(
    workspace_id: str,
    body: ProjectBriefSettingsIn,
    user: User = Depends(get_current_user),
    service: PaProjectService = Depends(get_pa_project_service),
):
    return await service.set_brief_enabled(user, workspace_id, body.enabled)


@route_pa.post(
    "/projects/{workspace_id}/followups",
    summary="[PA] 扫描项目未决项/下一步并生成跟进触发器",
)
async def pa_project_followups(
    workspace_id: str,
    user: User = Depends(get_current_user),
    service: PaProjectService = Depends(get_pa_project_service),
):
    return await service.scan_followups(user, workspace_id)


@route_pa.post("/projects/{workspace_id}/review", summary="[PA] 生成项目回顾（可带 period 幂等）")
async def pa_project_review(
    workspace_id: str,
    body: Optional[ProjectReviewIn] = None,
    user: User = Depends(get_current_user),
    service: PaProjectService = Depends(get_pa_project_service),
):
    return await service.review(
        user, workspace_id, period=body.period if body else None
    )


@route_pa.post(
    "/projects/{workspace_id}/log/{log_id}/memory",
    summary="[PA] 把已确认项目条目显式存入个人记忆",
)
async def pa_project_log_to_memory(
    workspace_id: str,
    log_id: int,
    body: ProjectMemoryPromoteIn,
    user: User = Depends(get_current_user),
    service: PaProjectService = Depends(get_pa_project_service),
):
    return await service.promote_to_memory(
        user,
        workspace_id,
        log_id,
        confirm=body.confirm,
        memory_type=body.memory_type,
    )


@route_pa.post("/projects/{workspace_id}/sync", summary="[PA] 手动触发项目会话 checkpoint 同步")
async def pa_project_sync(
    workspace_id: str,
    user: User = Depends(get_current_user),
    service: PaProjectService = Depends(get_pa_project_service),
):
    return await service.sync_project_sessions(user, workspace_id)


@route_pa.get("/task-templates", summary="[PA] 任务模板列表（内置只读 + 自定义）")
async def pa_list_task_templates(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    from .templates import list_templates  # noqa: PLC0415

    items = await list_templates(db, user)
    return {"items": items, "total": len(items)}


@route_pa.post("/task-templates", summary="[PA] 新建自定义任务模板")
async def pa_create_task_template(
    body: TaskTemplateIn,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    from .templates import create_template  # noqa: PLC0415

    return await create_template(db, user, body)


@route_pa.patch("/task-templates/{template_id}", summary="[PA] 编辑自定义任务模板")
async def pa_update_task_template(
    template_id: str,
    body: TaskTemplatePatchIn,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    from .templates import update_template  # noqa: PLC0415

    return await update_template(db, user, template_id, body)


@route_pa.delete("/task-templates/{template_id}", summary="[PA] 删除自定义任务模板")
async def pa_delete_task_template(
    template_id: str,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    from .templates import delete_template  # noqa: PLC0415

    return await delete_template(db, user, template_id)


@route_pa.get("/deliverable-presets", summary="[PA] 交付契约预设（版本化只读）")
async def pa_deliverable_presets(
    _user: User = Depends(get_current_user),
) -> dict[str, Any]:
    return {"presets": list_presets()}


@route_pa.post("/tasks", summary="[PA] Amy 创建并派发任务（TaskSpec）")
async def pa_create_task(
    body: TaskSpecIn,
    user: User = Depends(get_current_user),
    service: PaTaskService = Depends(get_pa_service),
    supervisor: EngineSupervisor = Depends(get_supervisor),
):
    task = await service._create_task(user, body, start=True, supervisor=supervisor)
    return await service.get_task(user, str(task.id))


@route_pa.get("/tasks", summary="[PA] 任务列表（阶段/项目/搜索/分页）")
async def pa_list_tasks(
    stage: Optional[str] = Query(None, max_length=32),
    project_id: Optional[str] = Query(None, max_length=64),
    workspace_id: Optional[str] = Query(None, max_length=64),
    session_id: Optional[str] = Query(None, max_length=64),
    model: Optional[str] = Query(None, max_length=32),
    q: str = Query("", max_length=200),
    since: Optional[str] = Query(None, max_length=64),
    until: Optional[str] = Query(None, max_length=64),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    user: User = Depends(get_current_user),
    service: PaTaskService = Depends(get_pa_service),
):
    return await service.list_tasks(
        user,
        stage=stage,
        project_id=project_id,
        workspace_id=workspace_id,
        session_id=session_id,
        model=model,
        q=q,
        since=since,
        until=until,
        limit=limit,
        offset=offset,
    )


@route_pa.get("/tasks/{task_id}", summary="[PA] 任务详情（含报告/注意力/证据/事件）")
async def pa_get_task(
    task_id: str,
    user: User = Depends(get_current_user),
    service: PaTaskService = Depends(get_pa_service),
):
    return await service.get_task(user, task_id)


@route_pa.get("/tasks/{task_id}/timeline", summary="[PA] 任务时间线")
async def pa_task_timeline(
    task_id: str,
    before_seq: Optional[int] = Query(None, ge=1),
    after_seq: Optional[int] = Query(None, ge=0),
    limit: int = Query(100, ge=1, le=500),
    user: User = Depends(get_current_user),
    service: PaTaskService = Depends(get_pa_service),
):
    return await service.timeline(
        user, task_id, before_seq=before_seq, after_seq=after_seq, limit=limit
    )


@route_pa.post("/tasks/{task_id}/inputs", summary="[PA] 追加持久输入（requestId 幂等）")
async def pa_enqueue_input(
    task_id: str,
    body: TaskInputIn,
    user: User = Depends(get_current_user),
    service: PaTaskService = Depends(get_pa_service),
):
    return await service.enqueue_task_input(
        user,
        task_id,
        text=body.text,
        kind=body.kind,
        request_id=body.request_id,
    )


@route_pa.post("/tasks/{task_id}/control", summary="[PA] 任务控制（continue/retry/stop/steer/done）")
async def pa_control_task(
    task_id: str,
    body: TaskControlIn,
    user: User = Depends(get_current_user),
    service: PaTaskService = Depends(get_pa_service),
    supervisor: EngineSupervisor = Depends(get_supervisor),
):
    return await service.control_task(user, task_id, body, supervisor=supervisor)


@route_pa.get("/prompts", summary="[PA] 提示词版本列表")
async def pa_list_prompts(
    scope: str = Query("default", max_length=120),
    _user: User = Depends(get_current_user),
    service: PaTaskService = Depends(get_pa_service),
):
    return await service.list_prompts(_user, scope=scope)


@route_pa.post("/prompts", summary="[PA] 新建不可变提示词版本（baseRevision 409 冲突）")
async def pa_create_prompt(
    body: PromptVersionIn,
    user: User = Depends(get_current_user),
    service: PaTaskService = Depends(get_pa_service),
):
    return await service.create_prompt_version(user, body)


@route_pa.post("/prompts/preview", summary="[PA] 预览提示词与默认差异")
async def pa_preview_prompt(
    body: PromptPreviewIn,
    user: User = Depends(get_current_user),
    service: PaTaskService = Depends(get_pa_service),
):
    return await service.preview_prompt(user, body)


@route_pa.post("/prompts/rollback", summary="[PA] 回滚到旧提示词（追加新版本）")
async def pa_rollback_prompt(
    body: PromptRollbackIn,
    user: User = Depends(get_current_user),
    service: PaTaskService = Depends(get_pa_service),
):
    return await service.rollback_prompt(user, body)


@route_pa.get("/prompts/diff", summary="[PA] 提示词版本差异")
async def pa_diff_prompt(
    scope: str = Query("default", max_length=120),
    from_version: int = Query(..., ge=1),
    to_version: int = Query(..., ge=1),
    user: User = Depends(get_current_user),
    service: PaTaskService = Depends(get_pa_service),
):
    return await service.diff_prompt(user, scope, from_version, to_version)


@route_pa.get("/tasks/{task_id}/summary", summary="[PA] Amy 读任务摘要（非全量 trace）")
async def pa_task_summary(
    task_id: str,
    user: User = Depends(get_current_user),
    service: PaTaskService = Depends(get_pa_service),
):
    return await service.amy_task_summary(user, task_id)


@route_pa.get("/tasks/{task_id}/export", summary="[PA] 导出单任务 JSONL 评测集（脱敏）")
async def pa_export_task(
    task_id: str,
    user: User = Depends(get_current_user),
    service: PaTaskService = Depends(get_pa_service),
):
    content = await service.export_task(user, task_id)
    return Response(
        content=content,
        media_type="application/x-ndjson",
        headers={"Content-Disposition": f'attachment; filename="pa-task-{task_id}.jsonl"'},
    )


@route_pa.delete("/tasks/{task_id}/data", summary="[PA] 删除任务数据并留审计")
async def pa_delete_task_data(
    task_id: str,
    user: User = Depends(get_current_user),
    service: PaTaskService = Depends(get_pa_service),
):
    return await service.delete_task_data(user, task_id)


@route_pa.post("/amy/propose", summary="[PA] Amy 根据对话生成 TaskSpec 草稿（待确认）")
async def pa_amy_propose(
    body: AmyProposeIn,
    user: User = Depends(get_current_user),
    service: PaTaskService = Depends(get_pa_service),
):
    return await service.amy_propose_task(user, body)


@route_pa.post("/amy/memory", summary="[PA] Amy 用户确认后写个人记忆（记忆门）")
async def pa_amy_memory(
    body: AmyMemoryIn,
    user: User = Depends(get_current_user),
    service: PaTaskService = Depends(get_pa_service),
):
    return await service.amy_memory_write(user, body)


@route_pa.get("/memory/recall", summary="[PA] 按目标召回可引用的个人记忆")
async def pa_memory_recall(
    q: str = Query("", max_length=2000),
    limit: int = Query(6, ge=1, le=8),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    from src.personal.context import public_items  # noqa: PLC0415
    from src.personal.service import PersonalService  # noqa: PLC0415

    pack = await PersonalService(db).recall(user, q, limit=limit)
    items = public_items(pack, limit=limit)
    return {"items": items, "count": len(items)}


@route_pa.get("/effects", summary="[PA] 持久 effect/outbox 列表")
async def pa_list_effects(
    status: Optional[str] = Query(None, max_length=16),
    limit: int = Query(100, ge=1, le=200),
    user: User = Depends(get_current_user),
    service: PaTaskService = Depends(get_pa_service),
):
    return await service.list_effects(user, status=status, limit=limit)


@route_pa.get("/health", summary="[PA] 控制面健康（只显示非健康项也可行动）")
async def pa_health(
    user: User = Depends(get_current_user),
    service: PaTaskService = Depends(get_pa_service),
):
    return await service.health(user)


@route_pa.get("/attention", summary="[PA] 统一待你处理列表")
async def pa_list_attention(
    status: Optional[str] = Query(None, max_length=16),
    task_id: Optional[str] = Query(None, max_length=64),
    limit: int = Query(100, ge=1, le=200),
    user: User = Depends(get_current_user),
    service: PaTaskService = Depends(get_pa_service),
):
    return await service.list_attention(user, status=status, task_id=task_id, limit=limit)


@route_pa.get("/attention/summary", summary="[PA] 注意力指标与最近回执（审批减负）")
async def pa_attention_summary(
    days: int = Query(7, ge=1, le=30),
    receipts_limit: int = Query(20, ge=1, le=50),
    user: User = Depends(get_current_user),
    service: PaTaskService = Depends(get_pa_service),
):
    return await service.attention_summary(
        user, days=days, receipts_limit=receipts_limit
    )


@route_pa.post("/attention/{attention_id}/respond", summary="[PA] 回答注意力（同一来源：Amy / Build）")
async def pa_respond_attention(
    attention_id: str,
    body: AttentionRespondIn,
    user: User = Depends(get_current_user),
    service: PaTaskService = Depends(get_pa_service),
    supervisor: EngineSupervisor = Depends(get_supervisor),
):
    return await service.respond_attention(
        user, attention_id, body, supervisor=supervisor
    )


@route_pa.get("/notifications", summary="[PA] 通知 outbox 列表")
async def pa_list_notifications(
    status: Optional[str] = Query(None, max_length=16),
    limit: int = Query(100, ge=1, le=200),
    user: User = Depends(get_current_user),
    service: PaTaskService = Depends(get_pa_service),
):
    return await service.list_notifications(user, status=status, limit=limit)


@route_pa.post("/notifications/{notification_id}/withdraw", summary="[PA] 撤回通知")
async def pa_withdraw_notification(
    notification_id: str,
    user: User = Depends(get_current_user),
    service: PaTaskService = Depends(get_pa_service),
):
    return await service.withdraw_notification(user, notification_id)


# ── 主动信息入口（Source/Trigger/Policy/Candidates）──────────────────


def get_pa_source_service(
    relation_db: AsyncSession = Depends(get_relation_db),
) -> PaSourceService:
    return PaSourceService(relation_db)


@route_pa.get("/sources", summary="[PA] 主动来源列表")
async def pa_list_sources(
    user: User = Depends(get_current_user),
    service: PaSourceService = Depends(get_pa_source_service),
):
    return await service.list_sources(user)


@route_pa.post("/sources", summary="[PA] 创建本地文件/定时测试来源")
async def pa_create_source(
    body: SourceIn,
    user: User = Depends(get_current_user),
    service: PaSourceService = Depends(get_pa_source_service),
):
    return await service.create_source(user, body)


@route_pa.post("/sources/{source_id}/poll", summary="[PA] 轮询来源（稳定 id 幂等）")
async def pa_poll_source(
    source_id: str,
    user: User = Depends(get_current_user),
    service: PaSourceService = Depends(get_pa_source_service),
    supervisor: EngineSupervisor = Depends(get_supervisor),
):
    return await service.poll_source(user, source_id, supervisor=supervisor)


@route_pa.get("/triggers", summary="[PA] Trigger/主动候选列表")
async def pa_list_triggers(
    status: Optional[str] = Query(None, max_length=32),
    source_id: Optional[str] = Query(None, max_length=64),
    limit: int = Query(100, ge=1, le=200),
    offset: int = Query(0, ge=0),
    user: User = Depends(get_current_user),
    service: PaSourceService = Depends(get_pa_source_service),
):
    return await service.list_triggers(
        user, status=status, source_id=source_id, limit=limit, offset=offset
    )


@route_pa.get("/triggers/{trigger_id}", summary="[PA] Trigger 详情")
async def pa_get_trigger(
    trigger_id: str,
    user: User = Depends(get_current_user),
    service: PaSourceService = Depends(get_pa_source_service),
):
    return await service.get_trigger(user, trigger_id)


@route_pa.post("/triggers/{trigger_id}/{action}", summary="[PA] Trigger 动作：dispatch/dismiss/ignore/observe/stop")
async def pa_trigger_action(
    trigger_id: str,
    action: str,
    user: User = Depends(get_current_user),
    service: PaSourceService = Depends(get_pa_source_service),
    supervisor: EngineSupervisor = Depends(get_supervisor),
):
    return await service.trigger_action(
        user, trigger_id, action, supervisor=supervisor
    )


@route_pa.get("/policy", summary="[PA] 主动策略当前版本与历史")
async def pa_get_policy(
    user: User = Depends(get_current_user),
    service: PaSourceService = Depends(get_pa_source_service),
):
    return await service.get_policy(user)


@route_pa.post("/policy", summary="[PA] 保存策略版本（baseRevision/confirm）")
async def pa_update_policy(
    body: PolicyIn,
    user: User = Depends(get_current_user),
    service: PaSourceService = Depends(get_pa_source_service),
):
    return await service.update_policy(user, body)


# ── agent 侧工具端点（runtime token 鉴权，供 out-of-tree pa-task 插件）──


def _grant_token(request: Request) -> Optional[str]:
    raw = request.headers.get("authorization") or ""
    return raw[7:].strip() if raw.lower().startswith("bearer ") else None


def _task_belongs_to_session(task: PaTask, session: BuildSession, user: User) -> bool:
    if task.user_id != user.id:
        return False
    if task.session_id == session.id or task.build_session_id == session.id:
        return True
    return getattr(session, "task_id", None) == task.id

async def _agent_task(
    request: Request, db: AsyncSession, task_id: Optional[str] = None
) -> tuple[Any, User, BuildSession, PaTask]:
    token = _grant_token(request)
    grant = await gateway.authorize_grant(
        token,
        audience="build.runtime",
        required_scopes=("pa:agent",),
        db=db,
    )
    if grant is None or not grant.user_id or not grant.session_id:
        raise HTTPException(status_code=401, detail="构建 token 无效或不属于 PA 任务")
    user = await db.get(User, grant.user_id)
    if user is None or not user.is_active:
        raise HTTPException(status_code=403, detail="构建账号不可用")
    from src.user.auth.service import bind_grant_tenant  # noqa: PLC0415

    await bind_grant_tenant(db, user, grant.tenant_id)
    try:
        sid = UUID(str(grant.session_id))
    except ValueError as exc:
        raise HTTPException(status_code=401, detail="构建会话 id 不合法") from exc
    session = await db.get(BuildSession, sid)
    if session is None or session.user_id != user.id:
        raise HTTPException(status_code=404, detail="构建会话不存在")
    task: PaTask | None = None
    if task_id:
        try:
            tid = UUID(str(task_id))
        except ValueError as exc:
            raise HTTPException(status_code=404, detail="PA 任务不存在") from exc
        task = await db.get(PaTask, tid)
        if task is None or not _task_belongs_to_session(task, session, user):
            raise HTTPException(status_code=404, detail="PA 任务不存在")
    else:
        task = await resolve_active_task(db, session)
        if task is None and getattr(session, "task_id", None):
            # 旧单任务数据/历史会话兼容：会话指针仍有效时回退
            legacy = await db.get(PaTask, session.task_id)
            if legacy is not None and _task_belongs_to_session(legacy, session, user):
                task = legacy
    if task is None:
        raise HTTPException(status_code=404, detail="当前构建会话没有活跃的 PA 任务")
    return grant, user, session, task


async def _current_run_id(db: AsyncSession, session_id: UUID) -> UUID | None:
    return (
        await db.execute(
            select(BuildRun.id)
            .where(BuildRun.session_id == session_id)
            .order_by(BuildRun.started_at.desc(), BuildRun.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


@route_pa.post("/tools/task_report", summary="[PA] worker 提交 TaskReport（runtime token）")
async def pa_tool_task_report(
    body: TaskReportIn,
    request: Request,
    relation_db: AsyncSession = Depends(get_relation_db),
):
    _grant, _user, session, task = await _agent_task(
        request, relation_db, getattr(body, "task_id", None)
    )
    service = PaTaskService(relation_db)
    report = await service.submit_report(
        task,
        body,
        run_id=await _current_run_id(relation_db, session.id),
        source="worker",
    )
    return {"ok": True, "report": report}


@route_pa.post("/tools/attention", summary="[PA] worker 创建注意力（runtime token）")
async def pa_tool_attention(
    body: AttentionToolIn,
    request: Request,
    relation_db: AsyncSession = Depends(get_relation_db),
):
    _grant, _user, _session, task = await _agent_task(
        request, relation_db, getattr(body, "task_id", None)
    )
    return await PaTaskService(relation_db).create_attention(task, body)


@route_pa.post("/tools/context_read", summary="[PA] 分页读任务上下文（runtime token）")
async def pa_tool_context_read(
    body: ContextReadIn,
    request: Request,
    relation_db: AsyncSession = Depends(get_relation_db),
):
    _grant, _user, _session, task = await _agent_task(
        request, relation_db, getattr(body, "task_id", None)
    )
    return await PaTaskService(relation_db).context_read(task, body)


@route_pa.post("/tools/evidence", summary="[PA] 追加任务证据（runtime token）")
async def pa_tool_evidence(
    body: EvidenceIn,
    request: Request,
    relation_db: AsyncSession = Depends(get_relation_db),
):
    _grant, _user, session, task = await _agent_task(
        request, relation_db, getattr(body, "task_id", None)
    )
    return await PaTaskService(relation_db).add_evidence(
        task,
        body,
        run_id=await _current_run_id(relation_db, session.id),
    )
