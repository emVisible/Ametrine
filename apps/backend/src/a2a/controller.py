"""公网 A2A 接口：显式发布管理、签名 Agent Card/公钥发现与无状态 JSON-RPC 握手。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from src.build.dsh import EngineSupervisor, get_supervisor
from src.client import get_relation_db
from src.middleware.tags import ControllerTag
from src.models import User
from src.user.auth.service import get_current_user

from .service import A2aService

route_a2a = APIRouter(prefix="/a2a", tags=[ControllerTag.user])
route_a2a_well_known = APIRouter(tags=[ControllerTag.user])


class A2aPublishIn(BaseModel):
    agent_id: str = Field(..., min_length=1, max_length=32)


class A2aPublicationUpdateIn(BaseModel):
    allow_requests: bool


class A2aRequestDecisionIn(BaseModel):
    note: str = Field("", max_length=1000)


class A2aRequestDispatchIn(BaseModel):
    workspace_id: str | None = Field(None, max_length=64)


class A2aOutboundPreviewIn(BaseModel):
    card_url: str = Field(..., min_length=1, max_length=1024)


class A2aOutboundRegisterIn(BaseModel):
    card_url: str = Field(..., min_length=1, max_length=1024)
    expected_card_sha256: str = Field(..., min_length=64, max_length=64)


class A2aOutboundSendIn(BaseModel):
    text: str = Field(..., min_length=1, max_length=2000)
    message_id: str | None = Field(None, max_length=80)


def _no_store(response: JSONResponse) -> JSONResponse:
    response.headers["Cache-Control"] = "no-store"
    return response


async def _card_response(db: AsyncSession, public_id: str) -> JSONResponse:
    try:
        card = await A2aService(db).public_card(public_id)
    except HTTPException as exc:
        return _no_store(
            JSONResponse(
                status_code=exc.status_code,
                content={
                    "error": {
                        "code": "agent_not_found",
                        "message": str(exc.detail),
                    }
                },
            )
        )
    return _no_store(JSONResponse(content=card))


async def _keys_response(db: AsyncSession) -> JSONResponse:
    return _no_store(JSONResponse(content=A2aService.public_keys()))


@route_a2a.get("/publications", summary="[A2A] 列出当前个人实例的公网名片发布")
async def a2a_publication_list(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    return await A2aService(db).list_publications(current_user)


@route_a2a.post("/publications", summary="[A2A] 发布/启用 Agent 的公网签名名片")
async def a2a_publication_publish(
    body: A2aPublishIn,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    return await A2aService(db).publish(current_user, body.agent_id)


@route_a2a.delete("/publications/{publication_id}", summary="[A2A] 停用公网 A2A 名片")
async def a2a_publication_disable(
    publication_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    return await A2aService(db).disable(current_user, publication_id)


@route_a2a.patch(
    "/publications/{publication_id}",
    summary="[A2A] 开关公网待审请求收件（不自动执行）",
)
async def a2a_publication_update(
    publication_id: str,
    body: A2aPublicationUpdateIn,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    return await A2aService(db).set_request_intake(
        current_user, publication_id, allow_requests=body.allow_requests
    )


@route_a2a.get("/requests", summary="[A2A] 查看公网入站请求收件箱")
async def a2a_request_list(
    status: str | None = Query(
        None, pattern="^(pending|accepted|rejected|dispatched)$"
    ),
    public_id: str | None = Query(None, max_length=32),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    return await A2aService(db).list_requests(
        current_user, status=status, public_id=public_id
    )


@route_a2a.post(
    "/requests/{request_id}/accept",
    summary="[A2A] 接受公网入站请求（仅记录处置，不自动执行）",
)
async def a2a_request_accept(
    request_id: str,
    body: A2aRequestDecisionIn | None = None,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    return await A2aService(db).decide_request(
        current_user,
        request_id,
        decision="accepted",
        note=(body.note if body else ""),
    )


@route_a2a.post(
    "/requests/{request_id}/reject",
    summary="[A2A] 拒绝公网入站请求",
)
async def a2a_request_reject(
    request_id: str,
    body: A2aRequestDecisionIn | None = None,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    return await A2aService(db).decide_request(
        current_user,
        request_id,
        decision="rejected",
        note=(body.note if body else ""),
    )


@route_a2a.post(
    "/requests/{request_id}/dispatch",
    summary="[A2A] 将公网入站请求转为 queued PA 任务（不自动启动）",
)
async def a2a_request_dispatch(
    request_id: str,
    body: A2aRequestDispatchIn | None = None,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    return await A2aService(db).dispatch_request(
        current_user,
        request_id,
        workspace_id=(body.workspace_id if body else None),
    )


@route_a2a.post(
    "/requests/{request_id}/start",
    summary="[A2A] 显式启动已转交的 queued PA 任务",
)
async def a2a_request_start(
    request_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
    supervisor: EngineSupervisor = Depends(get_supervisor),
):
    return await A2aService(db).start_request(
        current_user, request_id, supervisor=supervisor
    )


@route_a2a.post(
    "/outbound/targets/preview",
    summary="[A2A] 出站目标卡片预览（HTTPS + host allowlist + 公网 IP 校验）",
)
async def a2a_outbound_preview(
    body: A2aOutboundPreviewIn,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    return await A2aService(db).preview_outbound_target(current_user, body.card_url)


@route_a2a.get("/outbound/targets", summary="[A2A] 列出已登记的出站目标")
async def a2a_outbound_targets(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    return await A2aService(db).list_outbound_targets(current_user)


@route_a2a.post("/outbound/targets", summary="[A2A] 按指纹登记/确认出站目标")
async def a2a_outbound_register(
    body: A2aOutboundRegisterIn,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    return await A2aService(db).register_outbound_target(
        current_user,
        card_url=body.card_url,
        expected_card_sha256=body.expected_card_sha256,
    )


@route_a2a.post("/outbound/targets/{target_id}/check", summary="[A2A] 重新检查出站目标卡片指纹")
async def a2a_outbound_check(
    target_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    return await A2aService(db).check_outbound_target(current_user, target_id)


@route_a2a.delete("/outbound/targets/{target_id}", summary="[A2A] 删除出站目标及其消息记录")
async def a2a_outbound_delete(
    target_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    return await A2aService(db).delete_outbound_target(current_user, target_id)


@route_a2a.post(
    "/outbound/targets/{target_id}/messages",
    summary="[A2A] 主人显式向出站目标发送 message/send",
)
async def a2a_outbound_send(
    target_id: str,
    body: A2aOutboundSendIn,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    return await A2aService(db).send_outbound_message(
        current_user,
        target_id,
        text=body.text,
        message_id=body.message_id,
    )


@route_a2a.get("/outbound/requests", summary="[A2A] 列出出站消息记录（远端内容不可信）")
async def a2a_outbound_requests(
    target_id: str | None = Query(None, max_length=64),
    limit: int = Query(50, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    return await A2aService(db).list_outbound_requests(
        current_user, target_id=target_id, limit=limit
    )


@route_a2a.post(
    "/outbound/requests/{request_id}/refresh",
    summary="[A2A] 手动刷新出站远端任务状态（tasks/get）",
)
async def a2a_outbound_refresh(
    request_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    return await A2aService(db).refresh_outbound_request(current_user, request_id)


@route_a2a.get("/keys", summary="[A2A] 公网签名公钥集合（JWKS 风格，无鉴权）")
async def a2a_public_keys(db: AsyncSession = Depends(get_relation_db)):
    return await _keys_response(db)


@route_a2a.get(
    "/agents/{public_id}/agent-card",
    summary="[A2A] 已发布 Agent 的签名 Agent Card（无鉴权）",
)
async def a2a_public_agent_card(
    public_id: str, db: AsyncSession = Depends(get_relation_db)
):
    return await _card_response(db, public_id)


@route_a2a.get(
    "/agents/{public_id}/.well-known/agent-card.json",
    summary="[A2A] 签名 Agent Card（路径式 well-known 别名，无鉴权）",
)
async def a2a_public_agent_card_well_known_path(
    public_id: str, db: AsyncSession = Depends(get_relation_db)
):
    return await _card_response(db, public_id)


@route_a2a.post(
    "/agents/{public_id}/rpc",
    summary="[A2A] 公网无状态 A2A JSON-RPC 握手（message/send；无鉴权）",
)
async def a2a_public_rpc(
    public_id: str,
    request: Request,
    payload: Any = Body(...),
    db: AsyncSession = Depends(get_relation_db),
):
    request_id = payload.get("id") if isinstance(payload, dict) else None
    try:
        result = await A2aService(db).handle_rpc(public_id, payload)
    except HTTPException as exc:
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {"code": -32004, "message": str(exc.detail)},
            },
        )
    if result is None:
        return Response(status_code=202)
    return JSONResponse(content=result)


@route_a2a_well_known.get(
    "/.well-known/agent-card/{public_id}.json",
    summary="[A2A] 公网签名 Agent Card（标准 well-known 路径，无鉴权）",
)
async def a2a_well_known_agent_card(
    public_id: str, db: AsyncSession = Depends(get_relation_db)
):
    return await _card_response(db, public_id)


@route_a2a_well_known.get(
    "/.well-known/a2a-keys.json",
    summary="[A2A] 公网签名公钥（well-known 路径，无鉴权）",
)
async def a2a_well_known_keys(db: AsyncSession = Depends(get_relation_db)):
    return await _keys_response(db)
