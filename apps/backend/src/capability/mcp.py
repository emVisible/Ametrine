"""Agent MCP（HTTP JSON-RPC 2.0）工具网关：只接受委托令牌，按 scope 逐工具准入。"""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from src.models import PluginAudit
from src.version import APP_VERSION

from .agents import (
    AGENT_MCP_PROTOCOL_VERSION,
    AGENT_MCP_TOOLS,
    AgentRegistry,
)
from .service import CapabilityContext, scope_allowed

MCP_SECTIONS = ("all", "brief", "now", "activity", "project")


def _result(request_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def _error(request_id: Any, code: int, message: str) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "error": {"code": code, "message": message},
    }


class AgentMcpGateway:
    def __init__(self, db: AsyncSession):
        self.db = db
        self.registry = AgentRegistry(db)

    @staticmethod
    def _visible_tools(ctx: CapabilityContext) -> list[dict[str, Any]]:
        tools: list[dict[str, Any]] = []
        for tool in AGENT_MCP_TOOLS:
            required = tool.get("required_scope")
            if required and not scope_allowed(ctx.scopes, str(required)):
                continue
            tools.append(
                {
                    "name": tool["name"],
                    "description": tool["description"],
                    "inputSchema": tool["inputSchema"],
                }
            )
        return tools

    async def _audit(
        self,
        ctx: CapabilityContext,
        agent_id: str,
        *,
        tool_name: str,
        ok: bool,
        detail: dict[str, Any] | None = None,
    ) -> None:
        self.db.add(
            PluginAudit(
                tenant_id=ctx.tenant_id,
                user_id=ctx.user_id,
                profile="agent-protocol",
                action="agent_mcp_call",
                target=f"{agent_id}:{tool_name}"[:255],
                status="ok" if ok else "denied",
                detail=detail or {},
            )
        )
        await self.db.commit()

    async def handle(
        self, agent_id: str, token: str, payload: Any
    ) -> dict[str, Any] | None:
        """处理单条 JSON-RPC 请求；通知（无 id）返回 None（HTTP 202）。"""
        ctx, card = await self.registry.authenticate_delegation(token, agent_id)
        if not isinstance(payload, dict):
            return _error(None, -32600, "Invalid Request")
        request_id = payload.get("id")
        if "id" not in payload:
            return None
        if payload.get("jsonrpc") != "2.0" or not isinstance(payload.get("method"), str):
            return _error(request_id, -32600, "Invalid Request")
        method = str(payload["method"])
        if method == "initialize":
            return _result(
                request_id,
                {
                    "protocolVersion": AGENT_MCP_PROTOCOL_VERSION,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {
                        "name": "ametrine-agent",
                        "version": APP_VERSION,
                        "agent_id": card["id"],
                    },
                },
            )
        if method == "tools/list":
            return _result(request_id, {"tools": self._visible_tools(ctx)})
        if method == "tools/call":
            params = payload.get("params")
            if not isinstance(params, dict):
                return _error(request_id, -32602, "Invalid params")
            tool_name = params.get("name")
            arguments = params.get("arguments") or {}
            if not isinstance(tool_name, str) or not isinstance(arguments, dict):
                return _error(request_id, -32602, "Invalid params")
            tool = next(
                (item for item in AGENT_MCP_TOOLS if item["name"] == tool_name), None
            )
            if tool is None:
                await self._audit(
                    ctx,
                    agent_id,
                    tool_name=tool_name[:80],
                    ok=False,
                    detail={"error": "unknown_tool"},
                )
                return _error(request_id, -32602, f"Unknown tool: {tool_name}")
            required_scope = tool.get("required_scope")
            if required_scope and not scope_allowed(ctx.scopes, str(required_scope)):
                await self._audit(
                    ctx,
                    agent_id,
                    tool_name=tool_name,
                    ok=False,
                    detail={"error": "missing_scope", "required_scope": required_scope},
                )
                return _result(
                    request_id,
                    {
                        "content": [
                            {
                                "type": "text",
                                "text": f"missing_scope: {required_scope}",
                            }
                        ],
                        "isError": True,
                    },
                )
            if tool_name == "agent_whoami":
                data = {
                    "agent": card,
                    "instance": {"tenant_id": int(ctx.tenant_id or 0)},
                    "delegation": self.registry.delegation_summary(ctx),
                }
                await self._audit(
                    ctx,
                    agent_id,
                    tool_name=tool_name,
                    ok=True,
                    detail={"scopes": list(ctx.scopes)},
                )
                return _result(
                    request_id,
                    {
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps(data, ensure_ascii=False, sort_keys=True),
                            }
                        ],
                        "structuredContent": data,
                        "isError": False,
                    },
                )
            if tool_name == "list_understanding":
                raw_limit = arguments.get("limit", 20)
                if (
                    not isinstance(raw_limit, int)
                    or isinstance(raw_limit, bool)
                    or raw_limit < 1
                    or raw_limit > 50
                ):
                    await self._audit(
                        ctx,
                        agent_id,
                        tool_name=tool_name,
                        ok=False,
                        detail={"error": "invalid_limit"},
                    )
                    return _result(
                        request_id,
                        {
                            "content": [
                                {"type": "text", "text": "invalid_limit: 1..50"}
                            ],
                            "isError": True,
                        },
                    )
                if not ctx.workspace_id:
                    await self._audit(
                        ctx,
                        agent_id,
                        tool_name=tool_name,
                        ok=False,
                        detail={"error": "missing_workspace_scope"},
                    )
                    return _result(
                        request_id,
                        {
                            "content": [
                                {
                                    "type": "text",
                                    "text": "missing_workspace_scope: delegation must bind a workspace",
                                }
                            ],
                            "isError": True,
                        },
                    )
                from uuid import UUID  # noqa: PLC0415

                from src.models import BuildWorkspace  # noqa: PLC0415
                from src.pa.understanding_service import (  # noqa: PLC0415
                    load_active_fresh_claims,
                )

                try:
                    workspace_uuid = UUID(str(ctx.workspace_id))
                except (TypeError, ValueError):
                    workspace_uuid = None
                workspace = (
                    await self.db.get(BuildWorkspace, workspace_uuid)
                    if workspace_uuid is not None
                    else None
                )
                if (
                    workspace is None
                    or workspace.archived_at is not None
                    or workspace.tenant_id is None
                    or int(workspace.tenant_id) != int(ctx.tenant_id or 0)
                ):
                    await self._audit(
                        ctx,
                        agent_id,
                        tool_name=tool_name,
                        ok=False,
                        detail={"error": "workspace_not_found"},
                    )
                    return _result(
                        request_id,
                        {
                            "content": [
                                {
                                    "type": "text",
                                    "text": "workspace_not_found: delegated workspace is unavailable",
                                }
                            ],
                            "isError": True,
                        },
                    )
                claims = await load_active_fresh_claims(
                    self.db, workspace, limit=int(raw_limit)
                )
                items = []
                for claim, info in claims:
                    evidence = [
                        {
                            key: item[key]
                            for key in ("type", "path", "ref", "note", "result")
                            if item.get(key)
                        }
                        for item in (claim.evidence or [])
                        if isinstance(item, dict)
                    ]
                    items.append(
                        {
                            "id": str(claim.id),
                            "kind": claim.kind,
                            "text": claim.text,
                            "scope": dict(claim.scope or {}),
                            "verification": claim.verification,
                            "freshness": info.get("state"),
                            "evidence": evidence,
                            "updated_at": claim.updated_at.isoformat()
                            if claim.updated_at
                            else None,
                        }
                    )
                data = {
                    "workspace_id": str(workspace.id),
                    "project_name": workspace.name,
                    "count": len(items),
                    "understanding": items,
                }
                await self._audit(
                    ctx,
                    agent_id,
                    tool_name=tool_name,
                    ok=True,
                    detail={
                        "workspace_id": str(workspace.id),
                        "count": len(items),
                        "scopes": list(ctx.scopes),
                    },
                )
                return _result(
                    request_id,
                    {
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps(
                                    data, ensure_ascii=False, sort_keys=True
                                ),
                            }
                        ],
                        "structuredContent": data,
                        "isError": False,
                    },
                )
            if tool_name == "read_context":
                section = str(arguments.get("section") or "all").strip()
                if section not in MCP_SECTIONS:
                    await self._audit(
                        ctx,
                        agent_id,
                        tool_name=tool_name,
                        ok=False,
                        detail={"error": "invalid_section", "section": section[:40]},
                    )
                    return _result(
                        request_id,
                        {
                            "content": [
                                {
                                    "type": "text",
                                    "text": f"invalid_section: {section}",
                                }
                            ],
                            "isError": True,
                        },
                    )
                from src.agent.runtime_context import build_runtime_context  # noqa: PLC0415

                data = await build_runtime_context(
                    self.db, ctx.user, session_id=ctx.session_id, section=section
                )
                await self._audit(
                    ctx,
                    agent_id,
                    tool_name=tool_name,
                    ok=True,
                    detail={
                        "section": section,
                        "session_id": ctx.session_id,
                        "scopes": list(ctx.scopes),
                    },
                )
                return _result(
                    request_id,
                    {
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps(data, ensure_ascii=False, sort_keys=True),
                            }
                        ],
                        "structuredContent": data,
                        "isError": False,
                    },
                )
        return _error(request_id, -32601, f"Method not found: {method}")
