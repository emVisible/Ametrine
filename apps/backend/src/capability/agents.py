"""派生式 Agent Card 与按 Agent 委托能力令牌。

Agent 身份唯一来源是个人租户的 PersonalCompanion（默认 Amy + 自定义陪伴）：
不新建平行 agent 表；委托令牌复用 CapabilityGrant（meta.kind=agent_delegation）。
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.models import CapabilityGrant, PersonalCompanion, PluginAudit, User
from src.personal.companions import (
    DEFAULT_COMPANION_ID,
    ensure_companions,
    list_companions,
    normalize_companion_id,
)

from .service import (
    BUILD_PROJECT_SCOPE,
    PA_AGENT_SCOPE,
    CapabilityContext,
    CapabilityService,
    normalize_scopes,
)

AGENT_ALLOWED_SCOPES = (PA_AGENT_SCOPE, "build:context", BUILD_PROJECT_SCOPE)
AGENT_ALLOWED_AUDIENCES = ("build.runtime",)
AGENT_MAX_TTL_SECONDS = 7200
AGENT_DELEGATION_KIND = "agent_delegation"
AGENT_MCP_PROTOCOL_VERSION = "2024-11-05"
AGENT_MCP_TOOLS: tuple[dict[str, Any], ...] = (
    {
        "name": "agent_whoami",
        "description": "Return the authenticated agent card and current delegation summary.",
        "required_scope": None,
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "read_context",
        "description": (
            "Read the current user's bounded runtime context: personal context, "
            "memory preferences, recent activity and optional session project brief."
        ),
        "required_scope": "build:context",
        "inputSchema": {
            "type": "object",
            "properties": {
                "section": {
                    "type": "string",
                    "enum": ["all", "brief", "now", "activity", "project"],
                }
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "list_understanding",
        "description": (
            "List active, fresh project understanding claims for the delegated "
            "workspace only (read-only, with evidence/provenance). Candidates, "
            "stale claims and other workspaces are never returned."
        ),
        "required_scope": "build:context",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "minimum": 1, "maximum": 50},
            },
            "additionalProperties": False,
        },
    },
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _card_digest(core: dict[str, Any]) -> str:
    payload = json.dumps(
        core, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


class AgentRegistry:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def _companion(self, tenant_id: int, agent_id: str) -> PersonalCompanion:
        cid = normalize_companion_id(agent_id)
        await ensure_companions(self.db, int(tenant_id))
        row = await self.db.get(PersonalCompanion, (int(tenant_id), cid))
        if row is None:
            raise HTTPException(status_code=404, detail="Agent 不存在")
        return row

    async def _active_count(self, tenant_id: int, agent_id: str) -> int:
        return int(
            await self.db.scalar(
                select(func.count())
                .select_from(CapabilityGrant)
                .where(
                    CapabilityGrant.tenant_id == int(tenant_id),
                    CapabilityGrant.revoked_at.is_(None),
                    CapabilityGrant.expires_at > _now(),
                    CapabilityGrant.meta["kind"].astext == AGENT_DELEGATION_KIND,
                    CapabilityGrant.meta["agent_id"].astext == agent_id,
                )
            )
            or 0
        )

    @staticmethod
    def card_core(
        tenant_id: int, row: PersonalCompanion
    ) -> dict[str, Any]:
        return {
            "id": row.companion_id,
            "name": row.name,
            "role": "default" if row.companion_id == DEFAULT_COMPANION_ID else "companion",
            "status": "archived" if row.archived_at is not None else "active",
            "tenant_id": int(tenant_id),
            "allowed_scopes": list(AGENT_ALLOWED_SCOPES),
            "allowed_audiences": list(AGENT_ALLOWED_AUDIENCES),
            "max_ttl_seconds": AGENT_MAX_TTL_SECONDS,
        }

    async def _serialize_card(
        self, tenant_id: int, row: PersonalCompanion
    ) -> dict[str, Any]:
        from src.personal.charter import PersonalCharterService  # noqa: PLC0415

        core = self.card_core(tenant_id, row)
        policy = await PersonalCharterService(self.db).current_policy(int(tenant_id))
        effective_scopes = (
            [s for s in core["allowed_scopes"] if s in policy.allowed_scopes]
            if policy.delegation_enabled
            else []
        )
        if effective_scopes != core["allowed_scopes"]:
            core = {**core, "allowed_scopes": effective_scopes}
        effective_ttl = min(
            int(core["max_ttl_seconds"]), int(policy.max_delegation_ttl_seconds)
        )
        if effective_ttl != core["max_ttl_seconds"]:
            core = {**core, "max_ttl_seconds": effective_ttl}
        return {
            **core,
            "tagline": row.tagline or "",
            "color": row.color or "rose",
            "card_sha256": _card_digest(core),
            "active_delegations": await self._active_count(tenant_id, row.companion_id),
            "mcp": {
                "endpoint": f"/api/agents/{row.companion_id}/mcp",
                "transport": "http",
                "protocol": "jsonrpc-2.0/mcp",
                "protocol_version": AGENT_MCP_PROTOCOL_VERSION,
                "tools": [
                    {"name": tool["name"], "required_scope": tool["required_scope"]}
                    for tool in AGENT_MCP_TOOLS
                ],
            },
        }

    async def list_cards(self, tenant_id: int) -> list[dict[str, Any]]:
        rows = await list_companions(self.db, int(tenant_id))
        return [await self._serialize_card(int(tenant_id), row) for row in rows]

    async def get_card(self, tenant_id: int, agent_id: str) -> dict[str, Any]:
        row = await self._companion(tenant_id, agent_id)
        return await self._serialize_card(int(tenant_id), row)

    def _clean_scopes(self, scopes: Any) -> tuple[str, ...]:
        normalized = normalize_scopes(scopes)
        if any(item == "*" or item.endswith("*") for item in normalized):
            raise HTTPException(status_code=422, detail="agent 委托不允许通配符 scope")
        unknown = [item for item in normalized if item not in AGENT_ALLOWED_SCOPES]
        if unknown:
            raise HTTPException(
                status_code=403,
                detail=f"agent 委托不允许的 scope：{', '.join(unknown)}",
            )
        return normalized

    async def _validate_parent(
        self,
        *,
        user: User,
        tenant_id: int,
        agent_id: str,
        parent_jti: str,
        workspace_id: str | None,
        session_id: str | None,
    ) -> tuple[CapabilityGrant, dict[str, Any], str | None, str | None]:
        parent = await self.db.get(CapabilityGrant, parent_jti)
        if parent is None:
            raise HTTPException(status_code=404, detail="父委托不存在")
        meta = parent.meta or {}
        if int(parent.user_id) != int(user.id) or int(parent.tenant_id or 0) != int(tenant_id):
            raise HTTPException(status_code=403, detail="父委托不属于当前实例")
        if meta.get("kind") != AGENT_DELEGATION_KIND or str(meta.get("agent_id") or "") != agent_id:
            raise HTTPException(status_code=403, detail="父令牌不属于同一 agent 的委托")
        if parent.revoked_at is not None or (_aware(parent.expires_at) or _now()) <= _now():
            raise HTTPException(status_code=409, detail="父委托已撤销或已过期")
        if parent.workspace_id is not None:
            parent_ws = str(parent.workspace_id)
            if workspace_id is not None and workspace_id != parent_ws:
                raise HTTPException(status_code=403, detail="子委托 workspace 超出父委托范围")
            workspace_id = parent_ws
        if parent.session_id:
            if session_id is not None and session_id != parent.session_id:
                raise HTTPException(status_code=403, detail="子委托会话超出父委托范围")
            session_id = parent.session_id
        return parent, meta, workspace_id, session_id

    async def issue_delegation(
        self,
        user: User,
        tenant_id: int,
        agent_id: str,
        *,
        scopes: Any,
        audience: str = "build.runtime",
        ttl_seconds: int = 3600,
        workspace_id: str | None = None,
        session_id: str | None = None,
        parent_jti: str | None = None,
        reason: str = "",
    ) -> dict[str, Any]:
        row = await self._companion(tenant_id, agent_id)
        cid = row.companion_id
        card = await self._serialize_card(tenant_id, row)
        if row.archived_at is not None:
            raise HTTPException(status_code=409, detail="Agent 已归档，不能签发新委托")
        from src.personal.charter import PersonalCharterService  # noqa: PLC0415

        policy = await PersonalCharterService(self.db).current_policy(int(tenant_id))
        if not policy.delegation_enabled:
            raise HTTPException(status_code=403, detail="个人宪章已关闭代理委托")
        scope_tuple = self._clean_scopes(scopes)
        disallowed = [
            item for item in scope_tuple if item not in policy.allowed_scopes
        ]
        if disallowed:
            raise HTTPException(
                status_code=403,
                detail=f"个人宪章不允许委托 scope：{', '.join(disallowed)}",
            )
        audience_text = (audience or "").strip()
        if audience_text not in AGENT_ALLOWED_AUDIENCES:
            raise HTTPException(status_code=403, detail="agent 委托 audience 不在允许范围")
        max_ttl = min(AGENT_MAX_TTL_SECONDS, int(policy.max_delegation_ttl_seconds))
        if int(ttl_seconds) < 1 or int(ttl_seconds) > max_ttl:
            raise HTTPException(
                status_code=422,
                detail=f"ttl_seconds 必须在 1..{max_ttl} 之间",
            )
        if workspace_id is not None:
            try:
                workspace_id = str(UUID(str(workspace_id)))
            except (TypeError, ValueError) as exc:
                raise HTTPException(status_code=422, detail="workspace_id 不合法") from exc
        if session_id is not None:
            session_id = str(session_id).strip() or None
            if session_id is not None and len(session_id) > 128:
                raise HTTPException(status_code=422, detail="session_id 过长")
        clean_reason = (reason or "").strip()[:200]
        if policy.require_delegation_reason and not clean_reason:
            raise HTTPException(status_code=422, detail="个人宪章要求填写委托用途（reason）")
        active_count = await self._active_count(tenant_id, cid)
        if active_count >= int(policy.max_active_delegations_per_agent):
            raise HTTPException(
                status_code=409,
                detail=(
                    "该 Agent 活跃委托已达个人宪章上限"
                    f"（{policy.max_active_delegations_per_agent}）"
                ),
            )
        parent: CapabilityGrant | None = None
        if parent_jti:
            parent, _meta, workspace_id, session_id = await self._validate_parent(
                user=user,
                tenant_id=tenant_id,
                agent_id=cid,
                parent_jti=str(parent_jti),
                workspace_id=workspace_id,
                session_id=session_id,
            )
            act = [{"type": "delegation", "id": str(parent.jti)}]
        else:
            act = [
                {"type": "instance", "id": str(int(tenant_id))},
                {"type": "agent", "id": cid},
            ]
        service = CapabilityService(self.db)
        issued = await service.issue(
            user=user,
            tenant_id=int(tenant_id),
            scopes=scope_tuple,
            audience=audience_text,
            ttl_seconds=int(ttl_seconds),
            workspace_id=workspace_id,
            session_id=session_id,
            parent_jti=str(parent.jti) if parent is not None else None,
            act=act,
            created_by=user.id,
            meta={
                "kind": AGENT_DELEGATION_KIND,
                "agent_id": cid,
                "instance_id": int(tenant_id),
                "reason": clean_reason,
            },
        )
        ctx = issued.context
        self.db.add(
            PluginAudit(
                tenant_id=int(tenant_id),
                user_id=user.id,
                profile="capability",
                action="agent_delegation_issue",
                target=issued.jti,
                status="ok",
                detail={
                    "agent_id": cid,
                    "scopes": list(ctx.scopes),
                    "audience": ctx.audience,
                    "ttl_seconds": int(ttl_seconds),
                    "parent_jti": ctx.parent_jti,
                    "reason": clean_reason,
                },
            )
        )
        await self.db.commit()
        return {
            "token": issued.token,
            "jti": issued.jti,
            "agent_id": cid,
            "tenant_id": ctx.tenant_id,
            "audience": ctx.audience,
            "scopes": list(ctx.scopes),
            "act": [dict(item) for item in ctx.act],
            "expires_at": _iso(ctx.expires_at),
            "workspace_id": ctx.workspace_id,
            "session_id": ctx.session_id,
            "parent_jti": ctx.parent_jti,
            "card_sha256": card["card_sha256"],
        }

    async def list_delegations(
        self,
        tenant_id: int,
        agent_id: str,
        *,
        include_revoked: bool = False,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        row = await self._companion(tenant_id, agent_id)
        cid = row.companion_id
        stmt = select(CapabilityGrant).where(
            CapabilityGrant.tenant_id == int(tenant_id),
            CapabilityGrant.meta["kind"].astext == AGENT_DELEGATION_KIND,
            CapabilityGrant.meta["agent_id"].astext == cid,
        )
        if not include_revoked:
            stmt = stmt.where(
                CapabilityGrant.revoked_at.is_(None),
                CapabilityGrant.expires_at > _now(),
            )
        rows = (
            await self.db.execute(
                stmt.order_by(CapabilityGrant.issued_at.desc()).limit(min(int(limit), 200))
            )
        ).scalars().all()
        now = _now()
        out: list[dict[str, Any]] = []
        for grant in rows:
            status = (
                "revoked"
                if grant.revoked_at is not None
                else "expired"
                if (_aware(grant.expires_at) or now) <= now
                else "active"
            )
            out.append(
                {
                    **CapabilityService.serialize_grant(grant),
                    "status": status,
                    "agent_id": cid,
                    "reason": str((grant.meta or {}).get("reason") or ""),
                }
            )
        return out

    async def revoke_delegation(
        self,
        user: User,
        tenant_id: int,
        agent_id: str,
        jti: str,
        *,
        reason: str = "agent_delegation_revoked",
    ) -> bool:
        row = await self._companion(tenant_id, agent_id)
        cid = row.companion_id
        grant = await self.db.get(CapabilityGrant, jti)
        if grant is None:
            raise HTTPException(status_code=404, detail="委托不存在")
        meta = grant.meta or {}
        if (
            int(grant.tenant_id or 0) != int(tenant_id)
            or int(grant.user_id) != int(user.id)
            or meta.get("kind") != AGENT_DELEGATION_KIND
            or str(meta.get("agent_id") or "") != cid
        ):
            raise HTTPException(status_code=404, detail="委托不存在")
        revoked = await CapabilityService(self.db).revoke_jti(
            jti, reason=reason, owner_user_id=user.id
        )
        self.db.add(
            PluginAudit(
                tenant_id=int(tenant_id),
                user_id=user.id,
                profile="capability",
                action="agent_delegation_revoke",
                target=jti,
                status="ok",
                detail={"agent_id": cid, "revoked": bool(revoked), "reason": reason[:200]},
            )
        )
        await self.db.commit()
        return revoked

    async def revoke_all(
        self,
        user: User,
        tenant_id: int,
        agent_id: str,
        *,
        reason: str = "agent_delegation_revoked_all",
    ) -> int:
        row = await self._companion(tenant_id, agent_id)
        cid = row.companion_id
        now = _now()
        result = await self.db.execute(
            update(CapabilityGrant)
            .where(
                CapabilityGrant.tenant_id == int(tenant_id),
                CapabilityGrant.user_id == int(user.id),
                CapabilityGrant.revoked_at.is_(None),
                CapabilityGrant.expires_at > now,
                CapabilityGrant.meta["kind"].astext == AGENT_DELEGATION_KIND,
                CapabilityGrant.meta["agent_id"].astext == cid,
            )
            .values(revoked_at=now, revoke_reason=reason[:200])
        )
        count = int(result.rowcount or 0)
        self.db.add(
            PluginAudit(
                tenant_id=int(tenant_id),
                user_id=user.id,
                profile="capability",
                action="agent_delegation_revoke_all",
                target=cid,
                status="ok",
                detail={"agent_id": cid, "revoked": count, "reason": reason[:200]},
            )
        )
        await self.db.commit()
        return count

    async def authenticate_delegation(
        self, token: str, agent_id: str
    ) -> tuple[CapabilityContext, dict[str, Any]]:
        """校验委托令牌：签名/吊销/scope 之外的 agent act 与 meta 归属。"""
        if not token:
            raise HTTPException(status_code=401, detail="缺少能力令牌")
        ctx = await CapabilityService(self.db).verify(
            token,
            audience="build.runtime",
            required_agent_id=str(agent_id),
        )
        meta = ctx.grant.meta or {}
        if (
            meta.get("kind") != AGENT_DELEGATION_KIND
            or str(meta.get("agent_id") or "") != str(agent_id)
        ):
            raise HTTPException(status_code=403, detail="能力令牌不是该 agent 的委托")
        if ctx.tenant_id is None:
            raise HTTPException(status_code=403, detail="能力令牌缺少个人实例")
        # 委托令牌请求不经过 get_current_user；必须在这里激活租户作用域，
        # 否则 RLS 下的 build_workspace 等表读取会被默认拒绝（live 实测 list_understanding 返回 workspace_not_found）。
        ctx.bind_active_tenant()
        from src.rls import activate_rls_tenant  # noqa: PLC0415

        await activate_rls_tenant(self.db, int(ctx.tenant_id))
        card = await self.get_card(int(ctx.tenant_id), agent_id)
        return ctx, card

    @staticmethod
    def delegation_summary(ctx: CapabilityContext) -> dict[str, Any]:
        meta = ctx.grant.meta or {}
        return {
            "jti": ctx.jti,
            "scopes": list(ctx.scopes),
            "audience": ctx.audience,
            "session_id": ctx.session_id,
            "workspace_id": ctx.workspace_id,
            "expires_at": _iso(ctx.expires_at),
            "parent_jti": ctx.parent_jti,
            "act": [dict(item) for item in ctx.act],
            "reason": str(meta.get("reason") or ""),
        }

    async def self_identity(self, token: str, agent_id: str) -> dict[str, Any]:
        """委托令牌自省：必须是已签发且 act 绑定该 agent 的委托令牌。"""
        ctx, card = await self.authenticate_delegation(token, agent_id)
        return {
            "agent": card,
            "instance": {"tenant_id": int(ctx.tenant_id or 0)},
            "delegation": self.delegation_summary(ctx),
        }
