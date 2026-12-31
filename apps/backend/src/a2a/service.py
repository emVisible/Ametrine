"""公网 A2A 最小切片：显式发布 + 可离线验证的签名 Agent Card + 无状态公开握手端点。"""

from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timezone
from typing import Any
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.models import A2aAgentPublication, PersonalCompanion, PluginAudit, User
from src.personal.companions import get_companion, normalize_companion_id
from src.personal.service import PersonalService
from src.version import APP_VERSION

from .signing import (
    SIGNATURE_ALGORITHM,
    canonical_card_bytes,
    key_id,
    public_jwk,
    sign_agent_card,
)

CARD_FORMAT = "ametrine.a2a.agent_card.v1"
KEYS_FORMAT = "ametrine.a2a.keys.v1"
PUBLIC_SKILL_ID = "public-handshake"
PUBLIC_RPC_METHODS = ("message/send",)
MAX_A2A_MESSAGE_CHARS = 4000


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _rpc_error(request_id: Any, code: int, message: str) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "error": {"code": int(code), "message": message},
    }


def _extract_message_text(message: Any) -> str | None:
    if isinstance(message, str):
        return message.strip()
    if not isinstance(message, dict):
        return None
    parts = message.get("parts")
    if not isinstance(parts, list):
        return None
    texts: list[str] = []
    for part in parts:
        if not isinstance(part, dict):
            continue
        kind = str(part.get("kind") or part.get("type") or "text").strip().lower()
        text = part.get("text")
        if kind == "text" and isinstance(text, str):
            texts.append(text)
    if not texts:
        return None
    return "\n".join(texts).strip()


class A2aService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def _tenant_id(self, user: User) -> int:
        return await PersonalService(self.db).tenant_id(user)

    def _audit(
        self,
        user: User,
        *,
        tenant_id: int,
        action: str,
        target: str,
        detail: dict[str, Any] | None = None,
    ) -> None:
        self.db.add(
            PluginAudit(
                tenant_id=int(tenant_id),
                user_id=user.id,
                profile="a2a",
                action=action,
                target=target[:255],
                status="ok",
                detail=detail or {},
            )
        )

    @staticmethod
    def card_core(
        row: A2aAgentPublication, companion: PersonalCompanion
    ) -> dict[str, Any]:
        description = (companion.tagline or "").strip() or (
            f"{companion.name} · Ametrine personal agent"
        )
        public_id = row.public_id
        return {
            "format": CARD_FORMAT,
            "protocol": "a2a",
            "protocol_version": "1.0",
            "conformance": "public-handshake-subset",
            "public_id": public_id,
            "name": companion.name,
            "description": description[:500],
            "version": APP_VERSION,
            "provider": {"organization": "Ametrine"},
            "agent_card_url": f"/api/a2a/agents/{public_id}/agent-card",
            "agent_card_well_known_url": f"/.well-known/agent-card/{public_id}.json",
            "url": f"/api/a2a/agents/{public_id}/rpc",
            "public_keys_url": "/api/a2a/keys",
            "public_keys_well_known_url": "/.well-known/a2a-keys.json",
            "capabilities": {
                "streaming": False,
                "pushNotifications": False,
                "stateTransitionHistory": False,
                "publicHandshakeOnly": True,
            },
            "defaultInputModes": ["text/plain"],
            "defaultOutputModes": ["text/plain"],
            "skills": [
                {
                    "id": PUBLIC_SKILL_ID,
                    "name": "Public A2A handshake",
                    "description": (
                        "Returns public agent identity and capability boundary; "
                        "personal context, task execution and write tools require "
                        "explicit cross-instance delegation."
                    ),
                    "tags": ["public", "handshake", "read-only"],
                    "inputModes": ["text/plain"],
                    "outputModes": ["text/plain"],
                    "examples": ["你好，你能做什么？"],
                }
            ],
            "security": {
                "mode": "public_handshake_only",
                "requires_delegation_for_personal_data": True,
                "supported_methods": list(PUBLIC_RPC_METHODS),
            },
        }

    @classmethod
    def _serialize_publication(
        cls, row: A2aAgentPublication, companion: PersonalCompanion
    ) -> dict[str, Any]:
        core = cls.card_core(row, companion)
        return {
            "id": str(row.id),
            "public_id": row.public_id,
            "agent_id": row.agent_id,
            "name": companion.name,
            "enabled": bool(row.enabled),
            "card_url": core["agent_card_url"],
            "card_well_known_url": core["agent_card_well_known_url"],
            "rpc_url": core["url"],
            "public_keys_url": core["public_keys_url"],
            "public_keys_well_known_url": core["public_keys_well_known_url"],
            "key_id": key_id(),
            "signature_algorithm": SIGNATURE_ALGORITHM,
            "card_sha256": hashlib.sha256(canonical_card_bytes(core)).hexdigest(),
            "created_at": _iso(row.created_at),
            "updated_at": _iso(row.updated_at),
        }

    async def _companion(self, tenant_id: int, agent_id: str) -> PersonalCompanion:
        cid = normalize_companion_id(agent_id)
        return await get_companion(self.db, int(tenant_id), cid, allow_archived=True)

    async def list_publications(self, user: User) -> dict[str, Any]:
        tenant_id = await self._tenant_id(user)
        rows = (
            await self.db.execute(
                select(A2aAgentPublication)
                .where(A2aAgentPublication.tenant_id == int(tenant_id))
                .order_by(A2aAgentPublication.created_at.asc(), A2aAgentPublication.id.asc())
            )
        ).scalars().all()
        items: list[dict[str, Any]] = []
        for row in rows:
            companion = await self.db.get(
                PersonalCompanion, (int(tenant_id), row.agent_id)
            )
            if companion is None:
                continue
            items.append(self._serialize_publication(row, companion))
        return {"items": items, "total": len(items), "key_id": key_id()}

    async def publish(self, user: User, agent_id: str) -> dict[str, Any]:
        tenant_id = await self._tenant_id(user)
        companion = await self._companion(tenant_id, agent_id)
        if companion.archived_at is not None:
            raise HTTPException(status_code=409, detail="该代理已归档，不能发布公网 A2A 名片")
        row = await self.db.scalar(
            select(A2aAgentPublication).where(
                A2aAgentPublication.tenant_id == int(tenant_id),
                A2aAgentPublication.agent_id == companion.companion_id,
            )
        )
        action = "a2a_publication_enable"
        if row is None:
            public_id = ""
            for _ in range(5):
                candidate = f"a2a_{secrets.token_hex(8)}"
                exists = await self.db.scalar(
                    select(A2aAgentPublication.id).where(
                        A2aAgentPublication.public_id == candidate
                    )
                )
                if exists is None:
                    public_id = candidate
                    break
            if not public_id:
                raise HTTPException(status_code=503, detail="生成公网 A2A 标识失败，请重试")
            row = A2aAgentPublication(
                tenant_id=int(tenant_id),
                agent_id=companion.companion_id,
                public_id=public_id,
                enabled=True,
                created_by=user.id,
            )
            self.db.add(row)
            await self.db.flush()
            action = "a2a_publication_publish"
        elif not bool(row.enabled):
            row.enabled = True
            row.updated_at = _now()
            action = "a2a_publication_enable"
        else:
            # 幂等：重复发布/重复停用不重复写审计
            return self._serialize_publication(row, companion)
        self._audit(
            user,
            tenant_id=int(tenant_id),
            action=action,
            target=row.public_id,
            detail={"agent_id": companion.companion_id, "enabled": bool(row.enabled)},
        )
        await self.db.commit()
        await self.db.refresh(row)
        return self._serialize_publication(row, companion)

    async def disable(self, user: User, publication_id: str) -> dict[str, Any]:
        tenant_id = await self._tenant_id(user)
        try:
            pid = UUID(str(publication_id))
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=404, detail="A2A 发布不存在") from exc
        row = await self.db.scalar(
            select(A2aAgentPublication).where(
                A2aAgentPublication.id == pid,
                A2aAgentPublication.tenant_id == int(tenant_id),
            )
        )
        if row is None:
            raise HTTPException(status_code=404, detail="A2A 发布不存在")
        companion = await self.db.get(
            PersonalCompanion, (int(tenant_id), row.agent_id)
        )
        if companion is None:
            raise HTTPException(status_code=404, detail="代理不存在")
        if not row.enabled:
            return self._serialize_publication(row, companion)
        row.enabled = False
        row.updated_at = _now()
        self._audit(
            user,
            tenant_id=int(tenant_id),
            action="a2a_publication_disable",
            target=row.public_id,
            detail={"agent_id": row.agent_id, "enabled": False},
        )
        await self.db.commit()
        await self.db.refresh(row)
        return self._serialize_publication(row, companion)

    async def _enabled_publication(
        self, public_id: str
    ) -> tuple[A2aAgentPublication, PersonalCompanion]:
        clean = str(public_id or "").strip()
        row = await self.db.scalar(
            select(A2aAgentPublication).where(A2aAgentPublication.public_id == clean)
        )
        if row is None or not bool(row.enabled):
            raise HTTPException(status_code=404, detail="Agent 不存在或未发布公网 A2A 名片")
        companion = await self.db.get(
            PersonalCompanion, (int(row.tenant_id), row.agent_id)
        )
        if companion is None or companion.archived_at is not None:
            raise HTTPException(status_code=404, detail="Agent 不存在或未发布公网 A2A 名片")
        return row, companion

    async def public_card(self, public_id: str) -> dict[str, Any]:
        row, companion = await self._enabled_publication(public_id)
        return sign_agent_card(self.card_core(row, companion))

    @staticmethod
    def public_keys() -> dict[str, Any]:
        return {
            "format": KEYS_FORMAT,
            "signing_algorithm": SIGNATURE_ALGORITHM,
            "canonicalization": "json-sorted-keys-utf8",
            "keys": [public_jwk()],
        }

    async def handle_rpc(self, public_id: str, payload: Any) -> dict[str, Any] | None:
        """无状态公开 A2A JSON-RPC 握手：不读个人数据、不调模型、不写业务表。"""
        row, companion = await self._enabled_publication(public_id)
        if not isinstance(payload, dict):
            return _rpc_error(None, -32600, "Invalid Request")
        request_id = payload.get("id")
        if "id" not in payload:
            return None
        if payload.get("jsonrpc") != "2.0" or not isinstance(payload.get("method"), str):
            return _rpc_error(request_id, -32600, "Invalid Request")
        method = str(payload["method"])
        if method not in PUBLIC_RPC_METHODS:
            return _rpc_error(request_id, -32601, f"Method not found: {method}")
        params = payload.get("params")
        if not isinstance(params, dict) or "message" not in params:
            return _rpc_error(request_id, -32602, "Invalid params: message required")
        text = _extract_message_text(params.get("message"))
        if text is None or not text.strip() or len(text) > MAX_A2A_MESSAGE_CHARS:
            return _rpc_error(
                request_id,
                -32602,
                f"Invalid params: message text must be 1..{MAX_A2A_MESSAGE_CHARS} chars",
            )
        reply_text = (
            f"这是 {companion.name} 的公网 A2A 握手端点（{APP_VERSION}）。"
            "当前仅提供公开身份与能力声明；不访问个人记忆、上下文或任务，不调用模型，也不执行写操作。"
            "需要个人协作时，请由实例主人签发显式跨实例委托。"
        )
        reply = {
            "role": "agent",
            "messageId": str(uuid4()),
            "parts": [{"kind": "text", "text": reply_text}],
            "metadata": {
                "mode": "public_handshake",
                "public_id": row.public_id,
                "requires_delegation": True,
                "supported_methods": list(PUBLIC_RPC_METHODS),
                "skills": [PUBLIC_SKILL_ID],
            },
        }
        return {"jsonrpc": "2.0", "id": request_id, "result": reply}
