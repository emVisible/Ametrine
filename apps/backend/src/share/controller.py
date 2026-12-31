"""跨租户共享合同 API：生命周期、密钥轮换、e2ee 密文与能力令牌访问。"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse
from sqlalchemy.ext.asyncio import AsyncSession

from src.client import get_relation_db
from src.middleware.tags import ControllerTag
from src.models import User
from src.user.auth.service import get_current_user

from .dto import (
    ShareCapabilityIn,
    ShareCiphertextIn,
    ShareContractCreateIn,
    ShareContractRevokeIn,
    ShareDisputeCreateIn,
    ShareDisputeEntryCreateIn,
    ShareDisputeResolveIn,
    ShareKeyRotateIn,
    ShareNoteCreateIn,
    ShareNoteResolveIn,
    ShareProposalCreateIn,
    ShareProposalResolveIn,
    ShareTaskInputIn,
)
from .service import ShareContractService

route_share = APIRouter(prefix="/share", tags=[ControllerTag.user])


def _bearer(request: Request) -> Optional[str]:
    raw = request.headers.get("authorization") or ""
    if raw.lower().startswith("bearer "):
        return raw[7:].strip() or None
    return None


@route_share.post("/contracts", summary="[Share] 发起跨租户共享合同（owner 租户管理员）")
async def share_contract_create(
    body: ShareContractCreateIn,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    return await ShareContractService(db).create_contract(
        current_user,
        grantee_tenant_id=body.grantee_tenant_id,
        resource_type=body.resource_type,
        resource_id=body.resource_id,
        mode=body.mode,
        scopes=body.scopes,
        wrapped_key=body.wrapped_key,
        expires_at=body.expires_at,
        meta=body.meta,
    )


@route_share.get("/contracts", summary="[Share] 我的活动租户相关共享合同")
async def share_contract_list(
    direction: str = Query("all", pattern="^(owned|received|all)$"),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    return await ShareContractService(db).list_contracts(
        current_user, direction=direction
    )


@route_share.get(
    "/contracts/{contract_id}/notes",
    summary="[Share] 列出共享合同协作批注（project/agent_task 生效合同）",
)
async def share_contract_note_list(
    contract_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    return await ShareContractService(db).list_notes(current_user, contract_id)


@route_share.post(
    "/contracts/{contract_id}/notes",
    summary="[Share] 新增共享合同协作批注/建议",
)
async def share_contract_note_create(
    contract_id: str,
    body: ShareNoteCreateIn,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    return await ShareContractService(db).create_note(
        current_user, contract_id, kind=body.kind, body=body.body
    )


@route_share.post(
    "/contracts/{contract_id}/notes/{note_id}/resolve",
    summary="[Share] 决议接收方协作批注（提供方管理员）",
)
async def share_contract_note_resolve(
    contract_id: str,
    note_id: str,
    body: ShareNoteResolveIn,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    return await ShareContractService(db).resolve_note(
        current_user, contract_id, note_id, decision=body.decision
    )


@route_share.get(
    "/contracts/{contract_id}/disputes",
    summary="[Share] 列出共享合同争议（project/agent_task 生效合同成员）",
)
async def share_contract_dispute_list(
    contract_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    return await ShareContractService(db).list_disputes(current_user, contract_id)


@route_share.post(
    "/contracts/{contract_id}/disputes",
    summary="[Share] 发起共享合同争议（project/agent_task 生效合同成员）",
)
async def share_contract_dispute_open(
    contract_id: str,
    body: ShareDisputeCreateIn,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    return await ShareContractService(db).open_dispute(
        current_user,
        contract_id,
        kind=body.kind,
        body=body.body,
        requested_remedy=body.requested_remedy,
    )


@route_share.get(
    "/contracts/{contract_id}/disputes/{dispute_id}",
    summary="[Share] 查看共享合同争议详情与陈述/举证条目",
)
async def share_contract_dispute_detail(
    contract_id: str,
    dispute_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    return await ShareContractService(db).get_dispute(
        current_user, contract_id, dispute_id
    )


@route_share.post(
    "/contracts/{contract_id}/disputes/{dispute_id}/entries",
    summary="[Share] 在 open 争议中追加陈述/举证条目",
)
async def share_contract_dispute_entry_add(
    contract_id: str,
    dispute_id: str,
    body: ShareDisputeEntryCreateIn,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    return await ShareContractService(db).add_dispute_entry(
        current_user,
        contract_id,
        dispute_id,
        kind=body.kind,
        body=body.body,
    )


@route_share.post(
    "/contracts/{contract_id}/disputes/{dispute_id}/resolve",
    summary="[Share] 裁决共享合同争议（提供方管理员）",
)
async def share_contract_dispute_resolve(
    contract_id: str,
    dispute_id: str,
    body: ShareDisputeResolveIn,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    return await ShareContractService(db).resolve_dispute(
        current_user,
        contract_id,
        dispute_id,
        decision=body.decision,
        note=body.note,
    )


@route_share.post(
    "/contracts/{contract_id}/disputes/{dispute_id}/withdraw",
    summary="[Share] 撤回共享合同争议（发起方管理员）",
)
async def share_contract_dispute_withdraw(
    contract_id: str,
    dispute_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    return await ShareContractService(db).withdraw_dispute(
        current_user, contract_id, dispute_id
    )


@route_share.get(
    "/contracts/{contract_id}/proposals",
    summary="[Share] 列出共享合同项目提案（project 生效合同成员）",
)
async def share_contract_proposal_list(
    contract_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    return await ShareContractService(db).list_proposals(current_user, contract_id)


@route_share.post(
    "/contracts/{contract_id}/proposals/{proposal_id}/resolve",
    summary="[Share] 决议项目提案（提供方管理员）",
)
async def share_contract_proposal_resolve(
    contract_id: str,
    proposal_id: str,
    body: ShareProposalResolveIn,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    return await ShareContractService(db).resolve_proposal(
        current_user, contract_id, proposal_id, decision=body.decision
    )


@route_share.post("/contracts/{contract_id}/accept", summary="[Share] 目标租户接受共享合同")
async def share_contract_accept(
    contract_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    return await ShareContractService(db).accept_contract(current_user, contract_id)


@route_share.post("/contracts/{contract_id}/reject", summary="[Share] 目标租户拒绝共享合同")
async def share_contract_reject(
    contract_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    return await ShareContractService(db).reject_contract(current_user, contract_id)


@route_share.post("/contracts/{contract_id}/revoke", summary="[Share] 撤销共享合同（任一方管理员）")
async def share_contract_revoke(
    contract_id: str,
    body: Optional[ShareContractRevokeIn] = None,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    return await ShareContractService(db).revoke_contract(
        current_user, contract_id, reason=(body.reason if body else "")
    )


@route_share.post(
    "/contracts/{contract_id}/keys/rotate",
    summary="[Share] 轮换共享密钥（可信模式服务端生成/包裹；e2ee 需上传新包裹）",
)
async def share_contract_rotate_key(
    contract_id: str,
    body: Optional[ShareKeyRotateIn] = None,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    return await ShareContractService(db).rotate_key(
        current_user,
        contract_id,
        wrapped_key=(body.wrapped_key if body else None),
    )


@route_share.put(
    "/contracts/{contract_id}/ciphertext",
    summary="[Share] 上传 e2ee_space 不透明密文载荷（owner 管理员）",
)
async def share_contract_upload_ciphertext(
    contract_id: str,
    body: ShareCiphertextIn,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    return await ShareContractService(db).upload_ciphertext(
        current_user, contract_id, ciphertext=body.ciphertext
    )


@route_share.post(
    "/contracts/{contract_id}/capabilities",
    summary="[Share] 授权租户成员签发共享短时能力令牌",
)
async def share_contract_capability(
    contract_id: str,
    body: Optional[ShareCapabilityIn] = None,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    payload = body or ShareCapabilityIn()
    return await ShareContractService(db).issue_capability(
        current_user,
        contract_id,
        ttl_seconds=payload.ttl_seconds,
        device_id=payload.device_id,
        scopes=payload.scopes,
    )


@route_share.get(
    "/access/contracts/{contract_id}/key",
    summary="[Share] 用共享能力令牌获取密钥（可信模式解包明文；e2ee 仅不透明包裹）",
)
async def share_access_key(
    contract_id: str,
    request: Request,
    db: AsyncSession = Depends(get_relation_db),
):
    return await ShareContractService(db).access_key(_bearer(request), contract_id)


@route_share.get(
    "/access/contracts/{contract_id}/content",
    summary="[Share] 用共享能力令牌获取 e2ee_space 密文载荷",
)
async def share_access_content(
    contract_id: str,
    request: Request,
    db: AsyncSession = Depends(get_relation_db),
):
    return await ShareContractService(db).access_content(_bearer(request), contract_id)


@route_share.get(
    "/access/contracts/{contract_id}/artifact",
    summary="[Share] 用共享能力令牌获取产物元数据（只读）",
)
async def share_access_artifact(
    contract_id: str,
    request: Request,
    db: AsyncSession = Depends(get_relation_db),
):
    return await ShareContractService(db).access_artifact(
        _bearer(request), contract_id
    )


@route_share.get(
    "/access/contracts/{contract_id}/memory",
    summary="[Share] 用共享能力令牌读取个人记忆只读快照",
)
async def share_access_memory(
    contract_id: str,
    request: Request,
    db: AsyncSession = Depends(get_relation_db),
):
    return await ShareContractService(db).access_memory(
        _bearer(request), contract_id
    )


@route_share.get(
    "/access/contracts/{contract_id}/project",
    summary="[Share] 用共享能力令牌读取项目黑板只读快照",
)
async def share_access_project(
    contract_id: str,
    request: Request,
    db: AsyncSession = Depends(get_relation_db),
):
    return await ShareContractService(db).access_project(
        _bearer(request), contract_id
    )


@route_share.get(
    "/access/contracts/{contract_id}/agent-task",
    summary="[Share] 用共享能力令牌读取代理任务只读摘要",
)
async def share_access_agent_task(
    contract_id: str,
    request: Request,
    db: AsyncSession = Depends(get_relation_db),
):
    return await ShareContractService(db).access_agent_task(
        _bearer(request), contract_id
    )


@route_share.post(
    "/access/contracts/{contract_id}/project/proposals",
    summary="[Share] 用共享能力令牌提交项目提案（写 scope）",
)
async def share_access_project_proposal_create(
    contract_id: str,
    body: ShareProposalCreateIn,
    request: Request,
    db: AsyncSession = Depends(get_relation_db),
):
    return await ShareContractService(db).submit_project_proposal(
        _bearer(request), contract_id, kind=body.kind, text=body.text
    )


@route_share.get(
    "/access/contracts/{contract_id}/project/proposals",
    summary="[Share] 用共享能力令牌查看项目提案状态（只读）",
)
async def share_access_project_proposal_list(
    contract_id: str,
    request: Request,
    db: AsyncSession = Depends(get_relation_db),
):
    return await ShareContractService(db).list_project_proposals(
        _bearer(request), contract_id
    )


@route_share.post(
    "/access/contracts/{contract_id}/agent-task/inputs",
    summary="[Share] 用共享能力令牌提交任务输入（写 scope）",
)
async def share_access_agent_task_input_create(
    contract_id: str,
    body: ShareTaskInputIn,
    request: Request,
    db: AsyncSession = Depends(get_relation_db),
):
    return await ShareContractService(db).submit_agent_task_input(
        _bearer(request),
        contract_id,
        text=body.text,
        request_id=body.request_id,
    )


@route_share.get(
    "/access/contracts/{contract_id}/artifact/content",
    summary="[Share] 用共享能力令牌下载产物内容（只读）",
)
async def share_access_artifact_content(
    contract_id: str,
    request: Request,
    db: AsyncSession = Depends(get_relation_db),
):
    path, artifact = await ShareContractService(db).access_artifact_content(
        _bearer(request), contract_id
    )
    filename = Path(artifact.title or artifact.path or str(artifact.id)).name or f"artifact-{artifact.id}"
    return FileResponse(
        path,
        media_type="application/octet-stream",
        filename=filename.replace("\n", " ").replace("\r", " "),
    )
