"""Agent 能力策略 API：管理员读写全局策略，用户可在允许时切换 agent/chat。"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from src.client import get_relation_db
from src.middleware.tags import ControllerTag
from src.models import User
from src.user.auth.service import get_admin_user, get_current_user, is_admin

from . import health as agent_health
from . import policy as policy_mod

route_agent = APIRouter(prefix="/agent", tags=[ControllerTag.agent])


class AgentUserModeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["agent", "chat"]


@route_agent.get("/policy", summary="[Agent] 当前有效能力策略（管理员可看全局策略）")
async def get_agent_policy(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
) -> dict[str, Any]:
    resolved = await policy_mod.resolve_agent_policy(db, current_user)
    return {
        "effective": resolved.policy.model_dump(mode="json"),
        "admin_policy": (
            resolved.admin_policy.model_dump(mode="json")
            if is_admin(current_user)
            else None
        ),
        "mode_source": resolved.mode_source,
        "user_mode": policy_mod.user_agent_mode(current_user),
        "user_mode_allowed": bool(resolved.admin_policy.allow_user_mode_switch),
        "runtime": policy_mod.runtime_readiness_info(),
    }


@route_agent.get("/health", summary="[Agent] 运行健康快照（runtime/队列/worker，按权限脱敏）")
async def get_agent_health(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
) -> dict[str, Any]:
    return await agent_health.agent_health_snapshot(
        db, current_user, is_admin=is_admin(current_user)
    )


@route_agent.put("/policy", summary="[Agent] 管理员更新全局能力策略")
async def put_agent_policy(
    body: policy_mod.AgentPolicyPatch,
    admin: User = Depends(get_admin_user),
    db: AsyncSession = Depends(get_relation_db),
) -> dict[str, Any]:
    try:
        saved = await policy_mod.save_admin_policy(db, actor=admin, patch=body)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    invalidated = await policy_mod.invalidate_agent_runtime_caches()
    resolved = await policy_mod.resolve_agent_policy(db, admin)
    return {
        "policy": saved.model_dump(mode="json"),
        "effective": resolved.policy.model_dump(mode="json"),
        "invalidated_runtimes": invalidated,
    }


@route_agent.put("/preferences", summary="[Agent] 当前用户切换 Amy 模式（受管理员策略限制）")
async def put_agent_preferences(
    body: AgentUserModeIn,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
) -> dict[str, Any]:
    admin_policy = await policy_mod.load_admin_policy(db)
    if not admin_policy.allow_user_mode_switch:
        raise HTTPException(status_code=403, detail="管理员未允许切换 Amy 模式")
    if admin_policy.mode == "chat" and body.mode == "agent":
        raise HTTPException(status_code=409, detail="当前部署为仅聊天模式，不能切换到智能体")
    row = await db.get(User, current_user.id)
    if row is None:
        raise HTTPException(status_code=404, detail="用户不存在")
    prefs = dict(row.preferences or {})
    agent_prefs = prefs.get("agent") if isinstance(prefs.get("agent"), dict) else {}
    prefs["agent"] = {**agent_prefs, "mode": body.mode}
    row.preferences = prefs
    await db.commit()
    await db.refresh(row)
    resolved = await policy_mod.resolve_agent_policy(db, row)
    return {
        "user_mode": body.mode,
        "effective_mode": resolved.policy.mode,
        "mode_source": resolved.mode_source,
    }
