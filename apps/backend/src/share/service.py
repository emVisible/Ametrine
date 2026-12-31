"""跨租户共享合同服务：显式双租户合同、能力令牌、密钥包裹/轮换/撤销、密文仓。"""

from __future__ import annotations

import base64
import copy
import hashlib
import os
from datetime import datetime, timezone
from typing import Any, Iterable
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.authz_policy import (
    CAP_SHARES_MANAGE,
    DEFAULT_CLEARANCE,
    load_tenant_actor,
    policy_engine,
    tenant_has_capability,
)
from src.capability.service import CapabilityContext, CapabilityService, normalize_scopes
from src.models import (
    Artifact,
    BuildWorkspace,
    Database,
    Device,
    PaAttention,
    PaEffect,
    PaEvidence,
    PaProjectState,
    PaTask,
    PaTaskInput,
    PaTaskReport,
    PersonalMemoryItem,
    PluginAudit,
    ShareContract,
    ShareContractDispute,
    ShareContractDisputeEntry,
    ShareContractKey,
    ShareContractNote,
    ShareContractProposal,
    Tenant,
    TenantMember,
    User,
)
from src.pa.common import TERMINAL_STAGES
from src.pa.events import append_task_event
from src.pa.project_context import build_project_brief
from src.pa.project_service import ENTRY_KINDS
from src.pa.project_state import append_project_log
from src.build import files as build_files
from src.rls import activate_rls_tenant, current_rls_context
from src.share import keywrap

SHARE_MODES = ("trusted_local_node", "e2ee_space")
SHARE_SCOPES = ("read", "write")
SHARE_RESOURCE_TYPES = ("database", "artifact", "project", "agent_task", "memory")
SHARE_CAPABILITY_AUDIENCE = "share.contract"
SHARE_CAPABILITY_PREFIX_SCOPES = {"read": "share:read", "write": "share:write"}
DEFAULT_SHARE_CAPABILITY_TTL = 900
MAX_SHARE_CAPABILITY_TTL = 3600
MEMORY_SHARE_MAX_ITEMS = 100
SHARE_DISPUTE_KINDS = (
    "scope_violation",
    "deliverable_quality",
    "evidence_discrepancy",
    "timeline",
    "other",
)
SHARE_DISPUTE_ENTRY_KINDS = ("statement", "evidence")
SHARE_DISPUTE_RESOLUTIONS = ("upheld", "rejected", "settled")
SHARE_DISPUTE_MAX_ENTRIES = 100

_MODE_CAPABILITIES: dict[str, dict[str, Any]] = {
    "trusted_local_node": {
        "mode": "trusted_local_node",
        "server_key_escrow": True,
        "server_can_decrypt": True,
        "standard_kb_access": True,
        "max_scopes": ["read", "write"],
        "key_delivery": "server_unwrapped",
        "key_wrap_scheme": "tenant_key_wrap",
        "revocation_effect": "immediate_server_access_denial",
        "synced_plaintext_recallable": False,
        "degraded": [],
        "degraded_reasons": {},
        "notice": (
            "可信本地节点：服务端按接收租户根密钥包裹/解包共享密钥，授权成员可按合同范围"
            "直接访问共享知识库；撤销立即拒绝后续访问，但已同步到对方设备的明文无法物理收回。"
        ),
        "recall_notice": "已同步的明文副本留在对方设备上，撤销合同或轮换密钥都无法物理收回。",
    },
    "e2ee_space": {
        "mode": "e2ee_space",
        "server_key_escrow": False,
        "server_can_decrypt": False,
        "standard_kb_access": False,
        "max_scopes": ["read"],
        "key_delivery": "opaque_wrapped_key",
        "key_wrap_scheme": "client_opaque",
        "revocation_effect": "future_ciphertext_and_key_fetch_denied",
        "synced_plaintext_recallable": False,
        "degraded": [
            "no_server_side_rag",
            "no_standard_kb_access",
            "no_write",
            "no_server_key_recovery",
            "no_physical_recall",
        ],
        "degraded_reasons": {
            "no_server_side_rag": "服务端没有明文密钥，无法代理解密或参与检索",
            "no_standard_kb_access": "只能通过共享能力令牌获取密文与包裹密钥，标准知识库列表不暴露",
            "no_write": "首批 e2ee_space 仅只读共享",
            "no_server_key_recovery": "服务端不托管明文密钥，客户端丢失密钥后无法恢复",
            "no_physical_recall": "已同步到对方设备的密文或明文无法物理收回",
        },
        "notice": (
            "e2ee-space：服务端只保存密文与不透明密钥包裹，无法解密、检索或写入；撤销与"
            "密钥轮换只阻止后续取密文和密钥，已同步的密文与明文在对方设备上无法物理收回。"
        ),
        "recall_notice": "已同步的密文与明文留在对方设备上，撤销合同或轮换密钥都无法物理收回。",
    },
}


def mode_capabilities(mode: str) -> dict[str, Any]:
    caps = _MODE_CAPABILITIES.get(mode)
    if caps is None:
        raise ValueError(f"未知共享模式：{mode}")
    return copy.deepcopy(caps)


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


def effective_status(row: ShareContract, now: datetime | None = None) -> str:
    if row.status in ("revoked", "rejected"):
        return row.status
    expires = _aware(row.expires_at)
    if expires is not None and expires <= (now or _now()):
        return "expired"
    return row.status


def serialize_contract(row: ShareContract) -> dict[str, Any]:
    caps = mode_capabilities(row.mode)
    ciphertext = row.ciphertext
    return {
        "id": str(row.id),
        "owner_tenant_id": int(row.owner_tenant_id),
        "grantee_tenant_id": int(row.grantee_tenant_id),
        "resource_type": row.resource_type,
        "resource_id": row.resource_id,
        "mode": row.mode,
        "scopes": list(row.scopes or []),
        "status": effective_status(row),
        "stored_status": row.status,
        "key_version": int(row.key_version or 0),
        "key_wrap_scheme": keywrap_scheme_for_mode(row.mode),
        "expires_at": _iso(row.expires_at),
        "created_by": row.created_by,
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
        "accepted_by": row.accepted_by,
        "accepted_at": _iso(row.accepted_at),
        "rejected_by": row.rejected_by,
        "rejected_at": _iso(row.rejected_at),
        "revoked_by": row.revoked_by,
        "revoked_at": _iso(row.revoked_at),
        "revoke_reason": row.revoke_reason or "",
        "ciphertext": {
            "uploaded": ciphertext is not None,
            "version": int(row.ciphertext_version or 0),
            "sha256": row.ciphertext_sha256,
            "bytes": len(ciphertext.encode("utf-8")) if ciphertext is not None else 0,
            "updated_at": _iso(row.ciphertext_updated_at),
        },
        "capabilities": caps,
        "degraded": list(caps["degraded"]),
        "degraded_reasons": dict(caps["degraded_reasons"]),
        "notice": caps["notice"],
        "recall_notice": caps["recall_notice"],
        "synced_plaintext_recallable": False,
        "meta": dict(row.meta or {}),
    }


def keywrap_scheme_for_mode(mode: str) -> str:
    return "tenant_key_wrap" if mode == "trusted_local_node" else "client_opaque"


def _serialize_key_meta(row: ShareContractKey) -> dict[str, Any]:
    return {
        "contract_id": str(row.contract_id),
        "version": int(row.version),
        "wrap_scheme": row.wrap_scheme,
        "recipient_tenant_id": int(row.recipient_tenant_id),
        "recipient_key_version": row.recipient_key_version,
        "created_at": _iso(row.created_at),
        "revoked_at": _iso(row.revoked_at),
        "revoke_reason": row.revoke_reason,
    }


async def trusted_database_permission(
    db: AsyncSession,
    *,
    user_id: int,
    database_id: int,
    owner_tenant_id: int,
    permission: str,
) -> bool:
    """可信本地节点合同：授权租户的活动成员按合同 scope 获得库级读/写。"""
    if permission not in ("read", "write"):
        return False
    user = await db.get(User, user_id)
    if user is None or user.is_active is False or user.tenant_id is None:
        return False
    active_tid = int(user.tenant_id)
    member = await db.scalar(
        select(TenantMember.id).where(
            TenantMember.tenant_id == active_tid,
            TenantMember.user_id == user_id,
        )
    )
    if member is None:
        return False
    now = _now()
    rows = (
        await db.execute(
            select(ShareContract).where(
                ShareContract.grantee_tenant_id == active_tid,
                ShareContract.owner_tenant_id == int(owner_tenant_id),
                ShareContract.resource_type == "database",
                ShareContract.resource_id == str(int(database_id)),
                ShareContract.mode == "trusted_local_node",
                ShareContract.status == "active",
                or_(
                    ShareContract.expires_at.is_(None),
                    ShareContract.expires_at > now,
                ),
            )
        )
    ).scalars().all()
    return any(permission in (row.scopes or []) for row in rows)


async def trusted_shared_database_ids(db: AsyncSession, grantee_tenant_id: int) -> set[int]:
    """授权租户当前可通过可信本地节点合同读取的知识库 id（不含 e2ee_space）。"""
    now = _now()
    rows = (
        await db.execute(
            select(ShareContract.resource_id).where(
                ShareContract.grantee_tenant_id == int(grantee_tenant_id),
                ShareContract.resource_type == "database",
                ShareContract.mode == "trusted_local_node",
                ShareContract.status == "active",
                or_(
                    ShareContract.expires_at.is_(None),
                    ShareContract.expires_at > now,
                ),
            )
        )
    ).scalars().all()
    ids: set[int] = set()
    for raw in rows:
        try:
            ids.add(int(raw))
        except (TypeError, ValueError):
            continue
    if not ids:
        return set()
    existing = (
        await db.execute(select(Database.id).where(Database.id.in_(ids)))
    ).scalars().all()
    return {int(item) for item in existing}


class ShareContractService:
    def __init__(self, db: AsyncSession):
        self.db = db

    # ── 审计 / 上下文校验 ─────────────────────────────────────────────
    def _audit(
        self,
        user_id: int | None,
        tenant_id: int | None,
        *,
        action: str,
        target: str,
        detail: dict[str, Any],
        status_text: str = "ok",
    ) -> None:
        self.db.add(
            PluginAudit(
                tenant_id=tenant_id,
                user_id=user_id,
                profile="share",
                action=action,
                target=target[:255],
                status=status_text,
                detail=detail,
            )
        )

    async def _owner_workspace(
        self, workspace_id: Any, owner_tenant_id: int
    ) -> BuildWorkspace | None:
        """显式跨租户读取 owner 工作区（仅合同校验/产物访问，短作用域后恢复 RLS 上下文）。"""
        previous = current_rls_context()
        await activate_rls_tenant(
            self.db, int(owner_tenant_id), bypass=True
        )
        try:
            return await self.db.get(BuildWorkspace, workspace_id)
        finally:
            await activate_rls_tenant(self.db, previous[0], bypass=previous[1])

    async def _contract_database(self, row: ShareContract) -> Database | None:
        try:
            db_id = int(row.resource_id)
        except (TypeError, ValueError):
            return None
        return await self.db.get(Database, db_id)

    async def _require_contract_clearance(
        self, user_id: int, row: ShareContract
    ) -> None:
        classification = "internal"
        if row.resource_type == "artifact":
            artifact = await self._contract_artifact(row)
            if artifact is None:
                raise HTTPException(status_code=404, detail="共享资源不存在")
        elif row.resource_type == "project":
            workspace = await self._contract_workspace(row)
            if workspace is None:
                raise HTTPException(status_code=404, detail="共享资源不存在")
        elif row.resource_type == "agent_task":
            task = await self._contract_task(row)
            if task is None:
                raise HTTPException(status_code=404, detail="共享资源不存在")
        elif row.resource_type == "memory":
            tenant = await self.db.get(Tenant, int(row.owner_tenant_id))
            if tenant is None or getattr(tenant, "mode", "") != "personal":
                raise HTTPException(status_code=404, detail="共享资源不存在")
        else:
            database = await self._contract_database(row)
            if database is None:
                raise HTTPException(status_code=404, detail="共享资源不存在")
            classification = database.classification
            if classification == "restricted":
                raise HTTPException(
                    status_code=403, detail="restricted 密级资源默认禁止跨租户共享"
                )
        actor = await load_tenant_actor(self.db, user_id, int(row.grantee_tenant_id))
        clearance = actor.clearance if actor is not None else DEFAULT_CLEARANCE
        if not policy_engine.clearance_allows(clearance, classification):
            raise HTTPException(
                status_code=403, detail="当前 clearance 低于共享资源密级"
            )

    async def _contract_artifact(self, row: ShareContract) -> Artifact | None:
        if row.resource_type != "artifact":
            return None
        try:
            aid = UUID(str(row.resource_id))
        except (TypeError, ValueError):
            return None
        artifact = await self.db.get(Artifact, aid)
        if artifact is None or artifact.deleted_at is not None:
            return None
        workspace = await self._owner_workspace(
            artifact.workspace_id, int(row.owner_tenant_id)
        )
        if workspace is None:
            return None
        owner_tid = (
            artifact.tenant_id
            if artifact.tenant_id is not None
            else workspace.tenant_id
        )
        if owner_tid is None or int(owner_tid) != int(row.owner_tenant_id):
            return None
        return artifact

    async def _validate_artifact_resource(
        self, owner_tenant_id: int, resource_id: str
    ) -> tuple[Artifact, BuildWorkspace]:
        try:
            aid = UUID(str(resource_id))
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail="产物资源 ID 不合法") from exc
        artifact = await self.db.get(Artifact, aid)
        if artifact is None or artifact.deleted_at is not None:
            raise HTTPException(status_code=404, detail="共享资源不存在")
        workspace = await self._owner_workspace(
            artifact.workspace_id, int(owner_tenant_id)
        )
        if workspace is None:
            raise HTTPException(status_code=404, detail="共享资源不存在")
        owner_tid = (
            artifact.tenant_id
            if artifact.tenant_id is not None
            else workspace.tenant_id
        )
        if owner_tid is None or int(owner_tid) != int(owner_tenant_id):
            raise HTTPException(status_code=404, detail="共享资源不存在")
        return artifact, workspace

    async def _load_artifact_for_contract(
        self, row: ShareContract
    ) -> tuple[Artifact, BuildWorkspace, Any]:
        if row.resource_type != "artifact":
            raise HTTPException(status_code=409, detail="该合同不是产物共享合同")
        artifact = await self._contract_artifact(row)
        if artifact is None:
            raise HTTPException(status_code=404, detail="共享产物不存在或已删除")
        workspace = await self._owner_workspace(
            artifact.workspace_id, int(row.owner_tenant_id)
        )
        if workspace is None:
            raise HTTPException(status_code=404, detail="共享产物不存在或已删除")
        try:
            path = build_files.resolve_workspace_file(workspace, artifact.path)
        except build_files.WorkspaceError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
        return artifact, workspace, path

    async def _contract_workspace(self, row: ShareContract) -> BuildWorkspace | None:
        if row.resource_type != "project":
            return None
        try:
            wid = UUID(str(row.resource_id))
        except (TypeError, ValueError):
            return None
        workspace = await self._owner_workspace(wid, int(row.owner_tenant_id))
        if workspace is None or workspace.archived_at is not None:
            return None
        if workspace.tenant_id is None or int(workspace.tenant_id) != int(
            row.owner_tenant_id
        ):
            return None
        return workspace

    async def _validate_project_resource(
        self, owner_tenant_id: int, resource_id: str
    ) -> BuildWorkspace:
        try:
            wid = UUID(str(resource_id))
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail="项目资源 ID 不合法") from exc
        workspace = await self._owner_workspace(wid, int(owner_tenant_id))
        if workspace is None:
            raise HTTPException(status_code=404, detail="共享资源不存在")
        if workspace.tenant_id is None or int(workspace.tenant_id) != int(owner_tenant_id):
            raise HTTPException(status_code=404, detail="共享资源不存在")
        if workspace.archived_at is not None:
            raise HTTPException(status_code=409, detail="项目已归档，不能发起共享")
        return workspace

    async def _contract_task(self, row: ShareContract) -> PaTask | None:
        if row.resource_type != "agent_task":
            return None
        try:
            tid = UUID(str(row.resource_id))
        except (TypeError, ValueError):
            return None
        previous = current_rls_context()
        await activate_rls_tenant(self.db, int(row.owner_tenant_id), bypass=True)
        try:
            task = await self.db.get(PaTask, tid)
        finally:
            await activate_rls_tenant(self.db, previous[0], bypass=previous[1])
        if task is None:
            return None
        if task.tenant_id is None or int(task.tenant_id) != int(row.owner_tenant_id):
            return None
        return task

    async def _validate_agent_task_resource(
        self, owner_tenant_id: int, resource_id: str
    ) -> PaTask:
        try:
            tid = UUID(str(resource_id))
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail="任务资源 ID 不合法") from exc
        previous = current_rls_context()
        await activate_rls_tenant(self.db, int(owner_tenant_id), bypass=True)
        try:
            task = await self.db.get(PaTask, tid)
        finally:
            await activate_rls_tenant(self.db, previous[0], bypass=previous[1])
        if task is None:
            raise HTTPException(status_code=404, detail="共享资源不存在")
        if task.tenant_id is None or int(task.tenant_id) != int(owner_tenant_id):
            raise HTTPException(status_code=404, detail="共享资源不存在")
        return task

    @staticmethod
    def _clip(text: Any, limit: int) -> str:
        return str(text or "").strip()[:limit]

    async def _collaboration_snapshot(self, contract_id: Any) -> dict[str, Any]:
        open_count = int(
            await self.db.scalar(
                select(func.count())
                .select_from(ShareContractNote)
                .where(
                    ShareContractNote.contract_id == contract_id,
                    ShareContractNote.status == "open",
                )
            )
            or 0
        )
        rows = (
            await self.db.execute(
                select(ShareContractNote)
                .where(
                    ShareContractNote.contract_id == contract_id,
                    ShareContractNote.status == "open",
                )
                .order_by(
                    ShareContractNote.created_at.desc(),
                    ShareContractNote.id.desc(),
                )
                .limit(5)
            )
        ).scalars().all()
        notes = [
            {
                "id": str(note.id),
                "author_side": note.author_side,
                "kind": note.kind,
                "body": self._clip(note.body, 500),
                "status": note.status,
                "created_at": _iso(note.created_at),
            }
            for note in reversed(rows)
        ]
        return {"open_count": open_count, "open_notes": notes}

    async def _dispute_snapshot(self, contract_id: Any) -> dict[str, Any]:
        """能力令牌快照里的争议摘要：只暴露计数与最多 5 条 open 争议裁剪正文。"""
        count_rows = (
            await self.db.execute(
                select(ShareContractDispute.status, func.count())
                .where(ShareContractDispute.contract_id == contract_id)
                .group_by(ShareContractDispute.status)
            )
        ).all()
        counts = {str(status): int(count) for status, count in count_rows}
        open_rows = (
            await self.db.execute(
                select(ShareContractDispute)
                .where(
                    ShareContractDispute.contract_id == contract_id,
                    ShareContractDispute.status == "open",
                )
                .order_by(
                    ShareContractDispute.created_at.desc(),
                    ShareContractDispute.id.desc(),
                )
                .limit(5)
            )
        ).scalars().all()
        return {
            "open_count": counts.get("open", 0),
            "resolved_count": counts.get("resolved", 0),
            "withdrawn_count": counts.get("withdrawn", 0),
            "open_disputes": [
                {
                    "id": str(row.id),
                    "opened_by_side": row.opened_by_side,
                    "kind": row.kind,
                    "body": self._clip(row.body, 300),
                    "status": row.status,
                    "created_at": _iso(row.created_at),
                }
                for row in reversed(open_rows)
            ],
        }

    @classmethod
    def _public_project_state(cls, state: dict[str, Any]) -> dict[str, Any]:
        """裁剪已确认项目状态：只透传已知键，限制条目与长度，不含候选/原始日志。"""
        entries_limit = 8
        out: dict[str, Any] = {
            "focus": cls._clip(state.get("focus"), 400),
            "brief": cls._clip(state.get("brief"), 600),
        }
        for bucket in (
            "decisions",
            "constraints",
            "open_loops",
            "next_steps",
            "notes",
        ):
            items: list[dict[str, Any]] = []
            raw_items = state.get(bucket)
            if isinstance(raw_items, list):
                for item in raw_items[-entries_limit:]:
                    if not isinstance(item, dict):
                        continue
                    text = cls._clip(item.get("text"), 300)
                    if not text:
                        continue
                    entry: dict[str, Any] = {
                        "text": text,
                        "actor": cls._clip(item.get("actor"), 40),
                        "created_at": cls._clip(item.get("created_at"), 40),
                    }
                    if isinstance(item.get("log_id"), int):
                        entry["log_id"] = item["log_id"]
                    items.append(entry)
            out[bucket] = items
        changes: list[dict[str, Any]] = []
        raw_changes = state.get("recent_changes")
        if isinstance(raw_changes, list):
            for item in raw_changes[-5:]:
                if not isinstance(item, dict):
                    continue
                summary = cls._clip(item.get("summary"), 300)
                if not summary:
                    continue
                files: list[str] = []
                for raw in (item.get("changed_files") or [])[:5]:
                    path = cls._clip(raw, 200)
                    if not path or path.startswith(("/", "~", "\\")) or ".." in path:
                        continue
                    files.append(path)
                entry = {
                    "summary": summary,
                    "changed_files": files,
                    "at": cls._clip(item.get("at"), 40),
                }
                if isinstance(item.get("log_id"), int):
                    entry["log_id"] = item["log_id"]
                changes.append(entry)
        out["recent_changes"] = changes
        return out

    async def _note_contract_for_member(
        self, user: User, contract_id: str, *, require_manager: bool = False
    ) -> tuple[ShareContract, str]:
        row = await self._load_contract(contract_id)
        active = getattr(user, "tenant_id", None)
        if active is None or int(active) not in (
            int(row.owner_tenant_id),
            int(row.grantee_tenant_id),
        ):
            raise HTTPException(status_code=404, detail="共享合同不存在")
        side = (
            "owner"
            if int(active) == int(row.owner_tenant_id)
            else "grantee"
        )
        if require_manager:
            await self._require_manager(user, int(active))
        else:
            await self._require_member(user, int(active))
        if row.resource_type not in ("project", "agent_task"):
            raise HTTPException(status_code=409, detail="该合同不支持协作批注")
        status = effective_status(row)
        if status != "active":
            raise HTTPException(
                status_code=409,
                detail=f"共享合同当前状态为 {status}，协作批注不可用",
            )
        return row, side

    @staticmethod
    def _serialize_note(row: ShareContractNote) -> dict[str, Any]:
        return {
            "id": str(row.id),
            "contract_id": str(row.contract_id),
            "author_side": row.author_side,
            "kind": row.kind,
            "body": row.body,
            "status": row.status,
            "created_at": _iso(row.created_at),
            "resolved_at": _iso(row.resolved_at),
        }

    async def list_notes(self, user: User, contract_id: str) -> dict[str, Any]:
        row, side = await self._note_contract_for_member(user, contract_id)
        notes = (
            await self.db.execute(
                select(ShareContractNote)
                .where(ShareContractNote.contract_id == row.id)
                .order_by(
                    ShareContractNote.created_at.asc(), ShareContractNote.id.asc()
                )
                .limit(200)
            )
        ).scalars().all()
        return {
            "contract_id": str(row.id),
            "side": side,
            "notes": [self._serialize_note(note) for note in notes],
        }

    async def create_note(
        self, user: User, contract_id: str, *, kind: str = "comment", body: str
    ) -> dict[str, Any]:
        row, side = await self._note_contract_for_member(user, contract_id)
        clean_kind = (kind or "comment").strip()
        if clean_kind not in ("comment", "suggestion"):
            raise HTTPException(status_code=422, detail="批注类型只允许 comment / suggestion")
        text = (body or "").strip()
        if not text:
            raise HTTPException(status_code=422, detail="批注内容不能为空")
        if len(text) > 2000:
            raise HTTPException(status_code=422, detail="批注内容不能超过 2000 字")
        note = ShareContractNote(
            contract_id=row.id,
            author_tenant_id=int(user.tenant_id),
            author_user_id=user.id,
            author_side=side,
            kind=clean_kind,
            body=text,
            status="open",
        )
        self.db.add(note)
        await self.db.flush()
        self._audit(
            user.id,
            int(row.grantee_tenant_id) if side == "grantee" else int(row.owner_tenant_id),
            action="collaboration_note_create",
            target=str(row.id),
            detail={"note_id": str(note.id), "kind": clean_kind, "side": side},
        )
        await self.db.commit()
        await self.db.refresh(note)
        return self._serialize_note(note)

    async def resolve_note(
        self,
        user: User,
        contract_id: str,
        note_id: str,
        *,
        decision: str,
    ) -> dict[str, Any]:
        row, side = await self._note_contract_for_member(
            user, contract_id, require_manager=True
        )
        if side != "owner":
            raise HTTPException(status_code=403, detail="仅提供方管理员可决议协作批注")
        if decision not in ("accepted", "declined"):
            raise HTTPException(status_code=422, detail="决议只允许 accepted / declined")
        try:
            nid = UUID(str(note_id))
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=404, detail="协作批注不存在") from exc
        note = await self.db.scalar(
            select(ShareContractNote).where(
                ShareContractNote.id == nid,
                ShareContractNote.contract_id == row.id,
            )
        )
        if note is None:
            raise HTTPException(status_code=404, detail="协作批注不存在")
        if note.status != "open":
            raise HTTPException(status_code=409, detail="该批注已处理")
        if note.author_side != "grantee":
            raise HTTPException(status_code=409, detail="仅接收方批注可被决议")
        note.status = decision
        note.resolved_by = user.id
        note.resolved_at = _now()
        self._audit(
            user.id,
            int(row.owner_tenant_id),
            action="collaboration_note_resolve",
            target=str(row.id),
            detail={"note_id": str(note.id), "decision": decision},
        )
        await self.db.commit()
        await self.db.refresh(note)
        return self._serialize_note(note)

    async def _dispute_contract_for_member(
        self, user: User, contract_id: str, *, require_manager: bool = False
    ) -> tuple[ShareContract, str]:
        row = await self._load_contract(contract_id)
        active = getattr(user, "tenant_id", None)
        if active is None or int(active) not in (
            int(row.owner_tenant_id),
            int(row.grantee_tenant_id),
        ):
            raise HTTPException(status_code=404, detail="共享合同不存在")
        side = "owner" if int(active) == int(row.owner_tenant_id) else "grantee"
        if require_manager:
            await self._require_manager(user, int(active))
        else:
            await self._require_member(user, int(active))
        if row.resource_type not in ("project", "agent_task"):
            raise HTTPException(status_code=409, detail="该合同不支持争议治理")
        status = effective_status(row)
        if status != "active":
            raise HTTPException(
                status_code=409,
                detail=f"共享合同当前状态为 {status}，争议治理不可用",
            )
        return row, side

    @staticmethod
    def _serialize_dispute(
        row: ShareContractDispute,
        *,
        entries_count: int | None = None,
        entries: list[ShareContractDisputeEntry] | None = None,
    ) -> dict[str, Any]:
        out: dict[str, Any] = {
            "id": str(row.id),
            "contract_id": str(row.contract_id),
            "opened_by_side": row.opened_by_side,
            "kind": row.kind,
            "body": row.body,
            "requested_remedy": row.requested_remedy or "",
            "status": row.status,
            "resolution": row.resolution,
            "resolution_note": row.resolution_note or "",
            "created_at": _iso(row.created_at),
            "resolved_at": _iso(row.resolved_at),
            "withdrawn_at": _iso(row.withdrawn_at),
        }
        if entries_count is not None:
            out["entries_count"] = int(entries_count)
        if entries is not None:
            out["entries"] = [
                ShareContractService._serialize_dispute_entry(entry)
                for entry in entries
            ]
        return out

    @staticmethod
    def _serialize_dispute_entry(row: ShareContractDisputeEntry) -> dict[str, Any]:
        return {
            "id": str(row.id),
            "dispute_id": str(row.dispute_id),
            "author_side": row.author_side,
            "kind": row.kind,
            "body": row.body,
            "created_at": _iso(row.created_at),
        }

    @staticmethod
    def _clean_dispute_text(value: Any, *, limit: int, label: str) -> str:
        text = str(value or "").strip()
        if not text:
            raise HTTPException(status_code=422, detail=f"{label}不能为空")
        if len(text) > limit:
            raise HTTPException(
                status_code=422, detail=f"{label}不能超过 {limit} 字"
            )
        return text

    async def _dispute_row(
        self, row: ShareContract, dispute_id: str
    ) -> ShareContractDispute:
        try:
            did = UUID(str(dispute_id))
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=404, detail="争议不存在") from exc
        dispute = await self.db.scalar(
            select(ShareContractDispute).where(
                ShareContractDispute.id == did,
                ShareContractDispute.contract_id == row.id,
            )
        )
        if dispute is None:
            raise HTTPException(status_code=404, detail="争议不存在")
        return dispute

    async def _dispute_entry_count(self, dispute_id: Any) -> int:
        return int(
            await self.db.scalar(
                select(func.count())
                .select_from(ShareContractDisputeEntry)
                .where(ShareContractDisputeEntry.dispute_id == dispute_id)
            )
            or 0
        )

    async def list_disputes(
        self, user: User, contract_id: str
    ) -> dict[str, Any]:
        row, side = await self._dispute_contract_for_member(user, contract_id)
        count_rows = (
            await self.db.execute(
                select(ShareContractDispute.status, func.count())
                .where(ShareContractDispute.contract_id == row.id)
                .group_by(ShareContractDispute.status)
            )
        ).all()
        counts = {"open": 0, "resolved": 0, "withdrawn": 0, "total": 0}
        for status, count in count_rows:
            clean = str(status or "")
            if clean in counts:
                counts[clean] = int(count)
            counts["total"] += int(count)
        rows = (
            await self.db.execute(
                select(ShareContractDispute)
                .where(ShareContractDispute.contract_id == row.id)
                .order_by(
                    ShareContractDispute.created_at.desc(),
                    ShareContractDispute.id.desc(),
                )
                .limit(200)
            )
        ).scalars().all()
        entry_counts: dict[Any, int] = {}
        if rows:
            entry_rows = (
                await self.db.execute(
                    select(
                        ShareContractDisputeEntry.dispute_id,
                        func.count(),
                    )
                    .where(
                        ShareContractDisputeEntry.dispute_id.in_(
                            [item.id for item in rows]
                        )
                    )
                    .group_by(ShareContractDisputeEntry.dispute_id)
                )
            ).all()
            entry_counts = {did: int(count) for did, count in entry_rows}
        return {
            "contract_id": str(row.id),
            "side": side,
            "counts": counts,
            "disputes": [
                self._serialize_dispute(
                    item, entries_count=entry_counts.get(item.id, 0)
                )
                for item in rows
            ],
        }

    async def get_dispute(
        self, user: User, contract_id: str, dispute_id: str
    ) -> dict[str, Any]:
        row, _side = await self._dispute_contract_for_member(user, contract_id)
        dispute = await self._dispute_row(row, dispute_id)
        entries = (
            await self.db.execute(
                select(ShareContractDisputeEntry)
                .where(ShareContractDisputeEntry.dispute_id == dispute.id)
                .order_by(
                    ShareContractDisputeEntry.created_at.asc(),
                    ShareContractDisputeEntry.id.asc(),
                )
                .limit(SHARE_DISPUTE_MAX_ENTRIES)
            )
        ).scalars().all()
        return self._serialize_dispute(
            dispute, entries_count=len(entries), entries=list(entries)
        )

    async def open_dispute(
        self,
        user: User,
        contract_id: str,
        *,
        kind: str = "other",
        body: str,
        requested_remedy: str = "",
    ) -> dict[str, Any]:
        row, side = await self._dispute_contract_for_member(user, contract_id)
        clean_kind = (kind or "other").strip()
        if clean_kind not in SHARE_DISPUTE_KINDS:
            raise HTTPException(status_code=422, detail="争议类型不合法")
        clean_body = self._clean_dispute_text(body, limit=2000, label="争议说明")
        remedy_raw = str(requested_remedy or "").strip()
        if len(remedy_raw) > 1000:
            raise HTTPException(status_code=422, detail="期望处理不能超过 1000 字")
        dispute = ShareContractDispute(
            contract_id=row.id,
            opened_by_tenant_id=int(user.tenant_id),
            opened_by_user_id=user.id,
            opened_by_side=side,
            kind=clean_kind,
            body=clean_body,
            requested_remedy=remedy_raw,
            status="open",
        )
        self.db.add(dispute)
        await self.db.flush()
        self._audit(
            user.id,
            int(user.tenant_id),
            action="share_contract_dispute_open",
            target=str(row.id),
            detail={
                "dispute_id": str(dispute.id),
                "kind": clean_kind,
                "opened_by_side": side,
            },
        )
        await self.db.commit()
        await self.db.refresh(dispute)
        return self._serialize_dispute(dispute, entries_count=0)

    async def add_dispute_entry(
        self,
        user: User,
        contract_id: str,
        dispute_id: str,
        *,
        kind: str = "statement",
        body: str,
    ) -> dict[str, Any]:
        row, side = await self._dispute_contract_for_member(user, contract_id)
        dispute = await self._dispute_row(row, dispute_id)
        clean_kind = (kind or "statement").strip()
        if clean_kind not in SHARE_DISPUTE_ENTRY_KINDS:
            raise HTTPException(status_code=422, detail="争议条目类型不合法")
        clean_body = self._clean_dispute_text(body, limit=2000, label="条目内容")
        if dispute.status != "open":
            raise HTTPException(status_code=409, detail="该争议已结束，不能再补充材料")
        existing = await self._dispute_entry_count(dispute.id)
        if existing >= SHARE_DISPUTE_MAX_ENTRIES:
            raise HTTPException(
                status_code=409,
                detail=f"争议条目已达上限（{SHARE_DISPUTE_MAX_ENTRIES} 条）",
            )
        entry = ShareContractDisputeEntry(
            dispute_id=dispute.id,
            author_tenant_id=int(user.tenant_id),
            author_user_id=user.id,
            author_side=side,
            kind=clean_kind,
            body=clean_body,
        )
        self.db.add(entry)
        await self.db.flush()
        self._audit(
            user.id,
            int(user.tenant_id),
            action="share_contract_dispute_entry_add",
            target=str(row.id),
            detail={
                "dispute_id": str(dispute.id),
                "entry_id": str(entry.id),
                "kind": clean_kind,
                "author_side": side,
            },
        )
        await self.db.commit()
        await self.db.refresh(entry)
        return self._serialize_dispute_entry(entry)

    async def resolve_dispute(
        self,
        user: User,
        contract_id: str,
        dispute_id: str,
        *,
        decision: str,
        note: str,
    ) -> dict[str, Any]:
        row, side = await self._dispute_contract_for_member(
            user, contract_id, require_manager=True
        )
        if side != "owner":
            raise HTTPException(status_code=403, detail="仅提供方管理员可裁决争议")
        clean_decision = (decision or "").strip()
        if clean_decision not in SHARE_DISPUTE_RESOLUTIONS:
            raise HTTPException(
                status_code=422, detail="裁决只允许 upheld / rejected / settled"
            )
        clean_note = self._clean_dispute_text(note, limit=2000, label="裁决说明")
        dispute = await self._dispute_row(row, dispute_id)
        if dispute.status != "open":
            raise HTTPException(status_code=409, detail="该争议已处理")
        dispute.status = "resolved"
        dispute.resolution = clean_decision
        dispute.resolution_note = clean_note
        dispute.resolved_by = user.id
        dispute.resolved_at = _now()
        self._audit(
            user.id,
            int(user.tenant_id),
            action="share_contract_dispute_resolve",
            target=str(row.id),
            detail={
                "dispute_id": str(dispute.id),
                "decision": clean_decision,
            },
        )
        await self.db.commit()
        await self.db.refresh(dispute)
        return self._serialize_dispute(
            dispute, entries_count=await self._dispute_entry_count(dispute.id)
        )

    async def withdraw_dispute(
        self, user: User, contract_id: str, dispute_id: str
    ) -> dict[str, Any]:
        row, side = await self._dispute_contract_for_member(
            user, contract_id, require_manager=True
        )
        dispute = await self._dispute_row(row, dispute_id)
        if dispute.opened_by_side != side:
            raise HTTPException(status_code=403, detail="仅发起方管理员可撤回争议")
        if dispute.status != "open":
            raise HTTPException(status_code=409, detail="该争议已处理")
        dispute.status = "withdrawn"
        dispute.withdrawn_by = user.id
        dispute.withdrawn_at = _now()
        self._audit(
            user.id,
            int(user.tenant_id),
            action="share_contract_dispute_withdraw",
            target=str(row.id),
            detail={"dispute_id": str(dispute.id)},
        )
        await self.db.commit()
        await self.db.refresh(dispute)
        return self._serialize_dispute(
            dispute, entries_count=await self._dispute_entry_count(dispute.id)
        )

    async def _proposal_contract_for_member(
        self, user: User, contract_id: str, *, require_manager: bool = False
    ) -> tuple[ShareContract, str]:
        row = await self._load_contract(contract_id)
        active = getattr(user, "tenant_id", None)
        if active is None or int(active) not in (
            int(row.owner_tenant_id),
            int(row.grantee_tenant_id),
        ):
            raise HTTPException(status_code=404, detail="共享合同不存在")
        side = "owner" if int(active) == int(row.owner_tenant_id) else "grantee"
        if require_manager:
            await self._require_manager(user, int(active))
        else:
            await self._require_member(user, int(active))
        if row.resource_type != "project":
            raise HTTPException(status_code=409, detail="该合同不支持项目提案")
        status = effective_status(row)
        if status != "active":
            raise HTTPException(
                status_code=409,
                detail=f"共享合同当前状态为 {status}，项目协作不可用",
            )
        return row, side

    @staticmethod
    def _serialize_proposal(row: ShareContractProposal) -> dict[str, Any]:
        return {
            "id": str(row.id),
            "contract_id": str(row.contract_id),
            "kind": row.kind,
            "text": row.text,
            "status": row.status,
            "applied_log_id": (
                int(row.applied_log_id)
                if row.applied_log_id is not None
                else None
            ),
            "created_at": _iso(row.created_at),
            "resolved_at": _iso(row.resolved_at),
        }

    async def submit_project_proposal(
        self,
        token: str | None,
        contract_id: str,
        *,
        kind: str,
        text: str,
    ) -> dict[str, Any]:
        ctx, row = await self.verify_capability(token, contract_id, permission="write")
        if row.resource_type != "project":
            raise HTTPException(status_code=409, detail="该合同不是项目共享合同")
        await self._require_contract_clearance(int(ctx.user_id), row)
        workspace = await self._contract_workspace(row)
        if workspace is None:
            raise HTTPException(status_code=404, detail="共享项目不存在或已归档")
        clean_kind = (kind or "").strip()
        if clean_kind not in ENTRY_KINDS:
            raise HTTPException(status_code=422, detail="提案类型不合法")
        clean_text = (text or "").strip()
        if not clean_text or len(clean_text) > 2000:
            raise HTTPException(status_code=422, detail="提案内容需要 1–2000 字符")
        proposal = ShareContractProposal(
            contract_id=row.id,
            author_tenant_id=int(ctx.tenant_id),
            author_user_id=int(ctx.user_id),
            kind=clean_kind,
            text=clean_text,
            status="open",
        )
        self.db.add(proposal)
        await self.db.flush()
        self._audit(
            ctx.user_id,
            int(row.grantee_tenant_id),
            action="project_proposal_submit",
            target=str(row.id),
            detail={"proposal_id": str(proposal.id), "kind": clean_kind},
        )
        await self.db.commit()
        await self.db.refresh(proposal)
        return self._serialize_proposal(proposal)

    async def list_project_proposals(
        self, token: str | None, contract_id: str
    ) -> dict[str, Any]:
        ctx, row = await self.verify_capability(token, contract_id, permission="read")
        if row.resource_type != "project":
            raise HTTPException(status_code=409, detail="该合同不是项目共享合同")
        await self._require_contract_clearance(int(ctx.user_id), row)
        workspace = await self._contract_workspace(row)
        if workspace is None:
            raise HTTPException(status_code=404, detail="共享项目不存在或已归档")
        rows = (
            await self.db.execute(
                select(ShareContractProposal)
                .where(ShareContractProposal.contract_id == row.id)
                .order_by(
                    ShareContractProposal.created_at.asc(),
                    ShareContractProposal.id.asc(),
                )
                .limit(200)
            )
        ).scalars().all()
        return {
            "contract_id": str(row.id),
            "proposals": [self._serialize_proposal(item) for item in rows],
        }

    async def list_proposals(
        self, user: User, contract_id: str
    ) -> dict[str, Any]:
        row, side = await self._proposal_contract_for_member(user, contract_id)
        rows = (
            await self.db.execute(
                select(ShareContractProposal)
                .where(ShareContractProposal.contract_id == row.id)
                .order_by(
                    ShareContractProposal.created_at.asc(),
                    ShareContractProposal.id.asc(),
                )
                .limit(200)
            )
        ).scalars().all()
        return {
            "contract_id": str(row.id),
            "side": side,
            "proposals": [self._serialize_proposal(item) for item in rows],
        }

    async def resolve_proposal(
        self,
        user: User,
        contract_id: str,
        proposal_id: str,
        *,
        decision: str,
    ) -> dict[str, Any]:
        row, side = await self._proposal_contract_for_member(
            user, contract_id, require_manager=True
        )
        if side != "owner":
            raise HTTPException(status_code=403, detail="仅提供方管理员可决议项目提案")
        if decision not in ("accepted", "declined"):
            raise HTTPException(status_code=422, detail="决议只允许 accepted / declined")
        try:
            pid = UUID(str(proposal_id))
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=404, detail="项目提案不存在") from exc
        proposal = await self.db.scalar(
            select(ShareContractProposal).where(
                ShareContractProposal.id == pid,
                ShareContractProposal.contract_id == row.id,
            )
        )
        if proposal is None:
            raise HTTPException(status_code=404, detail="项目提案不存在")
        if proposal.status != "open":
            raise HTTPException(status_code=409, detail="该提案已处理")
        workspace = await self._contract_workspace(row)
        if workspace is None:
            raise HTTPException(status_code=404, detail="共享项目不存在或已归档")
        log_id = None
        if decision == "accepted":
            log_row, _state = await append_project_log(
                self.db,
                workspace_id=workspace.id,
                user_id=user.id,
                kind=proposal.kind,
                status="applied",
                summary=proposal.text[:4000],
                payload={
                    "text": proposal.text,
                    "share_contract_id": str(row.id),
                    "share_proposal_id": str(proposal.id),
                },
                source={
                    "type": "share_contract",
                    "contract_id": str(row.id),
                    "proposal_id": str(proposal.id),
                    "workspace_id": str(workspace.id),
                },
                actor="share_contract",
                dedupe_key=f"share-proposal:{proposal.id}",
                tenant_id=int(row.owner_tenant_id),
                updated_by=user.id,
            )
            log_id = int(log_row.id)
            await self.db.refresh(proposal)
        proposal.status = decision
        proposal.resolved_by = user.id
        proposal.resolved_at = _now()
        if log_id is not None:
            proposal.applied_log_id = log_id
        self._audit(
            user.id,
            int(row.owner_tenant_id),
            action="project_proposal_resolve",
            target=str(row.id),
            detail={
                "proposal_id": str(proposal.id),
                "decision": decision,
                "applied_log_id": log_id,
            },
        )
        await self.db.commit()
        await self.db.refresh(proposal)
        return self._serialize_proposal(proposal)

    @staticmethod
    def _serialize_shared_task_input(row: PaTaskInput) -> dict[str, Any]:
        return {
            "id": str(row.id),
            "task_id": str(row.task_id),
            "kind": row.kind,
            "text": row.text,
            "status": row.status,
            "source": "share_contract",
            "created_at": _iso(row.created_at),
        }

    async def submit_agent_task_input(
        self,
        token: str | None,
        contract_id: str,
        *,
        text: str,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        ctx, row = await self.verify_capability(token, contract_id, permission="write")
        if row.resource_type != "agent_task":
            raise HTTPException(status_code=409, detail="该合同不是任务共享合同")
        await self._require_contract_clearance(int(ctx.user_id), row)
        task = await self._contract_task(row)
        if task is None:
            raise HTTPException(status_code=404, detail="共享任务不存在")
        if task.stage in TERMINAL_STAGES:
            raise HTTPException(status_code=409, detail="任务已结束，不能再追加输入")
        clean_text = (text or "").strip()
        if not clean_text or len(clean_text) > 4000:
            raise HTTPException(status_code=422, detail="任务输入需要 1–4000 字符")
        incoming_request_id: str | None = None
        if request_id is not None:
            raw_request = str(request_id).strip()
            prefix = f"share:{row.id}:"
            max_raw = 128 - len(prefix)
            if not raw_request or len(raw_request) > max_raw:
                raise HTTPException(
                    status_code=422,
                    detail=f"request_id 需要 1–{max_raw} 字符",
                )
            incoming_request_id = f"{prefix}{raw_request}"
            existing = await self.db.scalar(
                select(PaTaskInput).where(
                    PaTaskInput.task_id == task.id,
                    PaTaskInput.request_id == incoming_request_id,
                )
            )
            if existing is not None:
                return {
                    **self._serialize_shared_task_input(existing),
                    "idempotent": True,
                }
        input_row = PaTaskInput(
            task_id=task.id,
            request_id=incoming_request_id,
            kind="message",
            text=clean_text,
            status="pending",
            meta={
                "queued": True,
                "source": "share_contract",
                "share_contract_id": str(row.id),
                "author_tenant_id": int(ctx.tenant_id),
                "author_user_id": int(ctx.user_id),
            },
        )
        self.db.add(input_row)
        await self.db.flush()
        await append_task_event(
            self.db,
            task.id,
            "task/input_queued",
            {
                "input_id": str(input_row.id),
                "kind": input_row.kind,
                "text_len": len(clean_text),
                "source": "share_contract",
                "share_contract_id": str(row.id),
            },
            commit=False,
        )
        self.db.add(
            PaEffect(
                user_id=task.user_id,
                task_id=task.id,
                kind="task_input",
                dedupe_key=f"input:{input_row.id}",
                payload={"input_id": str(input_row.id), "task_id": str(task.id)},
                status="pending",
                attempts=0,
                max_attempts=3,
                available_at=_now(),
            )
        )
        self._audit(
            ctx.user_id,
            int(row.grantee_tenant_id),
            action="agent_task_input_submit",
            target=str(row.id),
            detail={
                "task_id": str(task.id),
                "input_id": str(input_row.id),
                "chars": len(clean_text),
            },
        )
        await self.db.commit()
        await self.db.refresh(input_row)
        return {
            **self._serialize_shared_task_input(input_row),
            "idempotent": False,
        }

    async def _require_manager(self, user: User, tenant_id: int) -> None:
        if user is None or user.is_active is False:
            raise HTTPException(status_code=403, detail="账号不可用")
        if getattr(user, "tenant_id", None) is None or int(user.tenant_id) != int(tenant_id):
            raise HTTPException(status_code=403, detail="请先切换到目标租户")
        if not await tenant_has_capability(
            self.db, user.id, int(tenant_id), CAP_SHARES_MANAGE
        ):
            raise HTTPException(
                status_code=403, detail="仅具备共享管理能力的租户成员可操作共享合同"
            )

    async def _require_member(self, user: User, tenant_id: int) -> None:
        if user is None or user.is_active is False:
            raise HTTPException(status_code=403, detail="账号不可用")
        if getattr(user, "tenant_id", None) is None or int(user.tenant_id) != int(tenant_id):
            raise HTTPException(status_code=403, detail="请先切换到目标租户")
        member = await self.db.scalar(
            select(TenantMember.id).where(
                TenantMember.tenant_id == int(tenant_id),
                TenantMember.user_id == user.id,
            )
        )
        if member is None:
            raise HTTPException(status_code=403, detail="不是该租户的成员")

    async def _load_contract(self, contract_id: str) -> ShareContract:
        try:
            cid = UUID(str(contract_id))
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=404, detail="共享合同不存在") from exc
        row = await self.db.get(ShareContract, cid)
        if row is None:
            raise HTTPException(status_code=404, detail="共享合同不存在")
        return row

    async def _contract_for_side(
        self, contract_id: str, user: User, side: str
    ) -> ShareContract:
        row = await self._load_contract(contract_id)
        active = getattr(user, "tenant_id", None)
        if active is None or int(active) not in (
            int(row.owner_tenant_id),
            int(row.grantee_tenant_id),
        ):
            raise HTTPException(status_code=404, detail="共享合同不存在")
        expected = (
            int(row.owner_tenant_id) if side == "owner" else int(row.grantee_tenant_id)
        )
        if int(active) != expected:
            raise HTTPException(status_code=403, detail="请先切换到合同对应的租户")
        return row

    async def _bump_grantee_epoch(self, tenant_id: int) -> None:
        await self.db.execute(
            update(Tenant)
            .where(Tenant.id == int(tenant_id))
            .values(acl_epoch=func.coalesce(Tenant.acl_epoch, 0) + 1)
        )

    # ── 资源/参数校验 ─────────────────────────────────────────────────
    async def _validate_memory_resource(
        self, owner_tenant_id: int, resource_id: str
    ) -> Tenant:
        tenant = await self.db.get(Tenant, int(owner_tenant_id))
        if tenant is None or getattr(tenant, "mode", "") != "personal":
            raise HTTPException(status_code=422, detail="只有个人租户可以共享记忆")
        if str(resource_id) != str(owner_tenant_id):
            raise HTTPException(
                status_code=422,
                detail="记忆共享的 resource_id 必须为当前个人租户 ID",
            )
        return tenant

    async def _clean_memory_contract_meta(
        self, owner_tenant_id: int, meta: dict[str, Any] | None
    ) -> tuple[str, list[str]]:
        """规整共享记忆范围：默认全部有效可信 user_core 记忆，或显式选中的记忆 ID。"""
        raw = (meta or {}).get("memory_ids")
        if raw is None:
            return "all_user_core", []
        if not isinstance(raw, list) or not raw or len(raw) > MEMORY_SHARE_MAX_ITEMS:
            raise HTTPException(
                status_code=422,
                detail=f"memory_ids 必须为 1–{MEMORY_SHARE_MAX_ITEMS} 个记忆 ID 的数组",
            )
        ids: list[str] = []
        for item in raw:
            if not isinstance(item, str) or not item.strip() or len(item) > 80:
                raise HTTPException(status_code=422, detail="memory_ids 包含非法记忆 ID")
            key = item.strip()
            if key not in ids:
                ids.append(key)
        rows = (
            await self.db.execute(
                select(PersonalMemoryItem).where(
                    PersonalMemoryItem.tenant_id == int(owner_tenant_id),
                    PersonalMemoryItem.id.in_(ids),
                )
            )
        ).scalars().all()
        by_id = {row.id: row for row in rows}
        if set(by_id) != set(ids):
            raise HTTPException(status_code=422, detail="部分记忆不存在或不属于当前个人租户")
        now = _now()
        for row in rows:
            if (
                row.status != "active"
                or row.trust_level != "trusted"
                or bool(row.tainted)
                or row.space != "user_core"
                or (row.valid_until is not None and _aware(row.valid_until) <= now)
            ):
                raise HTTPException(
                    status_code=422,
                    detail="只能共享有效且可信的 user_core 记忆",
                )
        return "selected", ids

    async def _validate_database_resource(
        self, owner_tenant_id: int, resource_type: str, resource_id: str
    ) -> Database:
        if resource_type not in SHARE_RESOURCE_TYPES:
            raise HTTPException(status_code=422, detail="不支持的共享资源类型")
        try:
            db_id = int(str(resource_id))
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail="知识库资源 ID 不合法") from exc
        database = await self.db.get(Database, db_id)
        if database is None:
            raise HTTPException(status_code=404, detail="共享资源不存在")
        if database.tenant_id is not None:
            if int(database.tenant_id) != int(owner_tenant_id):
                raise HTTPException(status_code=404, detail="共享资源不存在")
        else:
            owner_tenant = await self.db.get(Tenant, int(owner_tenant_id))
            if owner_tenant is None or owner_tenant.database_id != database.id:
                raise HTTPException(status_code=404, detail="共享资源不存在")
        return database

    @staticmethod
    def _normalize_scopes(mode: str, scopes: Iterable[str] | None) -> tuple[str, ...]:
        if not scopes:
            raise HTTPException(status_code=422, detail="scopes 至少需要 read")
        out: list[str] = []
        for raw in scopes:
            if not isinstance(raw, str) or raw not in SHARE_SCOPES:
                raise HTTPException(status_code=422, detail="共享 scope 只允许 read / write")
            if raw not in out:
                out.append(raw)
        if "read" not in out:
            raise HTTPException(status_code=422, detail="共享 scope 必须包含 read")
        if mode == "e2ee_space" and "write" in out:
            raise HTTPException(
                status_code=422, detail="e2ee_space 首批只支持只读共享，不能包含 write"
            )
        return tuple(out)

    async def _current_key(self, contract_id, version: int) -> ShareContractKey:
        row = await self.db.get(ShareContractKey, (contract_id, int(version)))
        if row is None:
            raise HTTPException(status_code=404, detail="共享密钥版本不存在")
        return row

    async def _revoke_keys(
        self, contract_id, *, reason: str, skip_version: int | None = None
    ) -> int:
        stmt = (
            update(ShareContractKey)
            .where(
                ShareContractKey.contract_id == contract_id,
                ShareContractKey.revoked_at.is_(None),
            )
            .values(revoked_at=_now(), revoke_reason=reason[:200])
        )
        if skip_version is not None:
            stmt = stmt.where(ShareContractKey.version != int(skip_version))
        result = await self.db.execute(stmt)
        return int(result.rowcount or 0)

    # ── 合同生命周期 ──────────────────────────────────────────────────
    async def create_contract(
        self,
        user: User,
        *,
        grantee_tenant_id: int,
        resource_type: str = "database",
        resource_id: str,
        mode: str = "trusted_local_node",
        scopes: Iterable[str] | None = None,
        wrapped_key: str | None = None,
        expires_at: datetime | None = None,
        meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        owner_tid = getattr(user, "tenant_id", None)
        if owner_tid is None:
            raise HTTPException(status_code=422, detail="缺少活动租户")
        await self._require_manager(user, int(owner_tid))
        if mode not in SHARE_MODES:
            raise HTTPException(status_code=422, detail="不支持的跨租户共享模式")
        scope_tuple = self._normalize_scopes(mode, scopes)
        grantee = await self.db.get(Tenant, int(grantee_tenant_id))
        if grantee is None:
            raise HTTPException(status_code=404, detail="目标租户不存在")
        if int(grantee_tenant_id) == int(owner_tid):
            raise HTTPException(status_code=422, detail="跨租户共享的目标租户不能是当前租户")
        if resource_type not in SHARE_RESOURCE_TYPES:
            raise HTTPException(status_code=422, detail="不支持的共享资源类型")
        resource_key = ""
        resource_meta: dict[str, Any] = {}
        classification = "internal"
        if resource_type == "database":
            database = await self._validate_database_resource(
                int(owner_tid), resource_type, resource_id
            )
            resource_key = str(database.id)
            classification = database.classification
        elif resource_type == "artifact":
            artifact, workspace = await self._validate_artifact_resource(
                int(owner_tid), resource_id
            )
            if mode != "trusted_local_node":
                raise HTTPException(
                    status_code=422, detail="产物共享仅支持 trusted_local_node 模式"
                )
            if scope_tuple != ("read",):
                raise HTTPException(
                    status_code=422, detail="产物共享仅支持 read 只读范围"
                )
            resource_key = str(artifact.id)
            resource_meta = {
                "artifact_title": artifact.title or artifact.path,
                "artifact_sha256": artifact.sha256,
                "workspace_id": str(workspace.id),
            }
        elif resource_type == "project":
            workspace = await self._validate_project_resource(
                int(owner_tid), resource_id
            )
            if mode == "e2ee_space":
                # e2ee_space 项目合同只传递客户端加密的项目快照（密文载荷），
                # 不授予实时项目状态/批注/提案访问；写范围与实时访问均被拒绝。
                if scope_tuple != ("read",):
                    raise HTTPException(status_code=422, detail="e2ee_space 项目合同仅支持 read")
                resource_key = str(workspace.id)
                resource_meta = {
                    "project_name": workspace.name,
                    "project_slug": workspace.slug or "",
                    "workspace_id": str(workspace.id),
                    "snapshot_only": True,
                }
            else:
                if mode != "trusted_local_node":
                    raise HTTPException(
                        status_code=422, detail="项目共享仅支持 trusted_local_node / e2ee_space 模式"
                    )
                scope_tuple = tuple(
                    item for item in ("read", "write") if item in scope_tuple
                )
                resource_key = str(workspace.id)
                resource_meta = {
                    "project_name": workspace.name,
                    "project_slug": workspace.slug or "",
                    "workspace_id": str(workspace.id),
                }
        elif resource_type == "agent_task":
            task = await self._validate_agent_task_resource(
                int(owner_tid), resource_id
            )
            if mode != "trusted_local_node":
                raise HTTPException(
                    status_code=422, detail="任务共享仅支持 trusted_local_node 模式"
                )
            scope_tuple = tuple(
                item for item in ("read", "write") if item in scope_tuple
            )
            resource_key = str(task.id)
            resource_meta = {
                "task_title": task.title,
                "task_stage": task.stage,
            }
        elif resource_type == "memory":
            await self._validate_memory_resource(int(owner_tid), resource_id)
            if mode != "trusted_local_node":
                raise HTTPException(
                    status_code=422, detail="记忆共享仅支持 trusted_local_node 模式"
                )
            if scope_tuple != ("read",):
                raise HTTPException(status_code=422, detail="记忆共享仅支持 read 只读范围")
            scope_tuple = ("read",)
            memory_scope, memory_ids = await self._clean_memory_contract_meta(
                int(owner_tid), meta
            )
            resource_key = str(owner_tid)
            resource_meta = {
                "memory_scope": memory_scope,
                "memory_ids": memory_ids,
            }
        if classification == "restricted":
            raise HTTPException(
                status_code=403,
                detail="restricted 密级资源默认禁止跨租户共享",
            )
        owner_actor = await load_tenant_actor(self.db, user.id, int(owner_tid))
        owner_clearance = (
            owner_actor.clearance if owner_actor is not None else DEFAULT_CLEARANCE
        )
        if not policy_engine.clearance_allows(
            owner_clearance, classification
        ):
            raise HTTPException(
                status_code=403,
                detail="当前 clearance 低于共享资源密级，不能发起共享",
            )
        expires = _aware(expires_at)
        if expires is not None and expires <= _now():
            raise HTTPException(status_code=422, detail="合同过期时间必须在未来")
        now = _now()
        existing = (
            await self.db.execute(
                select(ShareContract).where(
                    ShareContract.owner_tenant_id == int(owner_tid),
                    ShareContract.grantee_tenant_id == int(grantee_tenant_id),
                    ShareContract.resource_type == resource_type,
                    ShareContract.resource_id == resource_key,
                    ShareContract.mode == mode,
                    ShareContract.status.in_(("pending", "active")),
                )
            )
        ).scalars().all()
        if any(effective_status(row, now) in ("pending", "active") for row in existing):
            raise HTTPException(status_code=409, detail="该资源与目标租户已有待接受或生效中的共享合同")
        contract_id = uuid4()
        if mode == "trusted_local_node":
            raw_key = os.urandom(32)
            wrapped, recipient_key_version = await keywrap.wrap_share_key(
                self.db,
                tenant_id=int(grantee_tenant_id),
                contract_id=str(contract_id),
                version=1,
                raw_key=raw_key,
                created_by=user.id,
            )
            wrap_scheme = "tenant_key_wrap"
        else:
            cleaned = (wrapped_key or "").strip()
            if not cleaned:
                raise HTTPException(
                    status_code=422, detail="e2ee_space 必须提供客户端包裹后的 wrapped_key"
                )
            wrapped, recipient_key_version = cleaned, None
            wrap_scheme = "client_opaque"
        row = ShareContract(
            id=contract_id,
            owner_tenant_id=int(owner_tid),
            grantee_tenant_id=int(grantee_tenant_id),
            resource_type=resource_type,
            resource_id=resource_key,
            mode=mode,
            scopes=list(scope_tuple),
            status="pending",
            key_version=1,
            expires_at=expires,
            created_by=user.id,
            meta={**(meta or {}), **resource_meta},
        )
        self.db.add(row)
        self.db.add(
            ShareContractKey(
                contract_id=contract_id,
                version=1,
                wrapped_key=wrapped,
                wrap_scheme=wrap_scheme,
                recipient_tenant_id=int(grantee_tenant_id),
                recipient_key_version=recipient_key_version,
                created_by=user.id,
                meta={"mode": mode},
            )
        )
        self._audit(
            user.id,
            int(owner_tid),
            action="create",
            target=str(contract_id),
            detail={
                "grantee_tenant_id": int(grantee_tenant_id),
                "resource_type": resource_type,
                "resource_id": resource_key,
                "mode": mode,
                "scopes": list(scope_tuple),
                "key_version": 1,
                "wrap_scheme": wrap_scheme,
            },
        )
        await self.db.commit()
        await self.db.refresh(row)
        return serialize_contract(row)

    async def list_contracts(
        self, user: User, *, direction: str = "all"
    ) -> list[dict[str, Any]]:
        active = getattr(user, "tenant_id", None)
        if active is None:
            return []
        member = await self.db.scalar(
            select(TenantMember.id).where(
                TenantMember.tenant_id == int(active),
                TenantMember.user_id == user.id,
            )
        )
        if member is None:
            return []
        if direction == "owned":
            cond = ShareContract.owner_tenant_id == int(active)
        elif direction == "received":
            cond = ShareContract.grantee_tenant_id == int(active)
        else:
            cond = or_(
                ShareContract.owner_tenant_id == int(active),
                ShareContract.grantee_tenant_id == int(active),
            )
        rows = (
            await self.db.execute(
                select(ShareContract)
                .where(cond)
                .order_by(ShareContract.created_at.desc(), ShareContract.id)
                .limit(200)
            )
        ).scalars().all()
        return [serialize_contract(row) for row in rows]

    async def accept_contract(self, user: User, contract_id: str) -> dict[str, Any]:
        row = await self._contract_for_side(contract_id, user, "grantee")
        await self._require_manager(user, int(row.grantee_tenant_id))
        status = effective_status(row)
        if status == "expired":
            raise HTTPException(status_code=409, detail="共享合同已过期")
        if status != "pending":
            raise HTTPException(status_code=409, detail=f"共享合同当前状态为 {status}，不能接受")
        now = _now()
        row.status = "active"
        row.accepted_by = user.id
        row.accepted_at = now
        await self._bump_grantee_epoch(int(row.grantee_tenant_id))
        self._audit(
            user.id,
            int(row.grantee_tenant_id),
            action="accept",
            target=str(row.id),
            detail={"owner_tenant_id": int(row.owner_tenant_id), "mode": row.mode},
        )
        await self.db.commit()
        await self.db.refresh(row)
        return serialize_contract(row)

    async def reject_contract(self, user: User, contract_id: str) -> dict[str, Any]:
        row = await self._contract_for_side(contract_id, user, "grantee")
        await self._require_manager(user, int(row.grantee_tenant_id))
        status = effective_status(row)
        if status != "pending":
            raise HTTPException(status_code=409, detail=f"共享合同当前状态为 {status}，不能拒绝")
        now = _now()
        row.status = "rejected"
        row.rejected_by = user.id
        row.rejected_at = now
        await self._revoke_keys(row.id, reason="contract_rejected")
        self._audit(
            user.id,
            int(row.grantee_tenant_id),
            action="reject",
            target=str(row.id),
            detail={"owner_tenant_id": int(row.owner_tenant_id), "mode": row.mode},
        )
        await self.db.commit()
        await self.db.refresh(row)
        return serialize_contract(row)

    async def revoke_contract(
        self, user: User, contract_id: str, *, reason: str = ""
    ) -> dict[str, Any]:
        row = await self._load_contract(contract_id)
        active = getattr(user, "tenant_id", None)
        if active is None or int(active) not in (
            int(row.owner_tenant_id),
            int(row.grantee_tenant_id),
        ):
            raise HTTPException(status_code=404, detail="共享合同不存在")
        await self._require_manager(user, int(active))
        if row.status == "revoked":
            return {
                "ok": True,
                "revoked": False,
                "contract": serialize_contract(row),
            }
        if row.status == "rejected":
            raise HTTPException(status_code=409, detail="共享合同已被拒绝，无需撤销")
        now = _now()
        row.status = "revoked"
        row.revoked_by = user.id
        row.revoked_at = now
        row.revoke_reason = (reason or "").strip()[:500]
        await self._revoke_keys(
            row.id, reason=f"contract_revoked:{row.revoke_reason or 'user'}"
        )
        await self._bump_grantee_epoch(int(row.grantee_tenant_id))
        self._audit(
            user.id,
            int(active),
            action="revoke",
            target=str(row.id),
            detail={
                "reason": row.revoke_reason,
                "mode": row.mode,
                "key_version": int(row.key_version or 0),
            },
        )
        await self.db.commit()
        await self.db.refresh(row)
        return {
            "ok": True,
            "revoked": True,
            "contract": serialize_contract(row),
        }

    # ── 密钥轮换 / e2ee 密文载荷 ──────────────────────────────────────
    async def rotate_key(
        self, user: User, contract_id: str, *, wrapped_key: str | None = None
    ) -> dict[str, Any]:
        row = await self._contract_for_side(contract_id, user, "owner")
        await self._require_manager(user, int(row.owner_tenant_id))
        status = effective_status(row)
        if status not in ("pending", "active"):
            raise HTTPException(status_code=409, detail=f"共享合同当前状态为 {status}，不能轮换密钥")
        previous_version = int(row.key_version or 1)
        new_version = previous_version + 1
        if row.mode == "trusted_local_node":
            raw_key = os.urandom(32)
            wrapped, recipient_key_version = await keywrap.wrap_share_key(
                self.db,
                tenant_id=int(row.grantee_tenant_id),
                contract_id=str(row.id),
                version=new_version,
                raw_key=raw_key,
                created_by=user.id,
            )
            wrap_scheme = "tenant_key_wrap"
        else:
            cleaned = (wrapped_key or "").strip()
            if not cleaned:
                raise HTTPException(
                    status_code=422, detail="e2ee_space 轮换密钥必须提供新的 wrapped_key"
                )
            wrapped, recipient_key_version = cleaned, None
            wrap_scheme = "client_opaque"
        await self._revoke_keys(
            row.id, reason="key_rotated", skip_version=new_version
        )
        new_key = ShareContractKey(
            contract_id=row.id,
            version=new_version,
            wrapped_key=wrapped,
            wrap_scheme=wrap_scheme,
            recipient_tenant_id=int(row.grantee_tenant_id),
            recipient_key_version=recipient_key_version,
            created_by=user.id,
            meta={"mode": row.mode},
        )
        self.db.add(new_key)
        row.key_version = new_version
        await self._bump_grantee_epoch(int(row.grantee_tenant_id))
        self._audit(
            user.id,
            int(row.owner_tenant_id),
            action="key_rotate",
            target=str(row.id),
            detail={
                "previous_version": previous_version,
                "version": new_version,
                "wrap_scheme": wrap_scheme,
                "mode": row.mode,
            },
        )
        await self.db.commit()
        await self.db.refresh(row)
        await self.db.refresh(new_key)
        return {
            "ok": True,
            "contract": serialize_contract(row),
            "previous_version": previous_version,
            "key": _serialize_key_meta(new_key),
            "recall_notice": mode_capabilities(row.mode)["recall_notice"],
        }

    async def upload_ciphertext(
        self, user: User, contract_id: str, *, ciphertext: str
    ) -> dict[str, Any]:
        row = await self._contract_for_side(contract_id, user, "owner")
        await self._require_manager(user, int(row.owner_tenant_id))
        if row.mode != "e2ee_space":
            raise HTTPException(
                status_code=409,
                detail="仅 e2ee_space 合同保存不透明密文载荷；可信本地节点直接通过知识库权限访问",
            )
        status = effective_status(row)
        if status not in ("pending", "active"):
            raise HTTPException(status_code=409, detail=f"共享合同当前状态为 {status}，不能上传密文")
        text = ciphertext or ""
        if not text.strip():
            raise HTTPException(status_code=422, detail="密文不能为空")
        encoded = text.encode("utf-8")
        now = _now()
        row.ciphertext = text
        row.ciphertext_sha256 = hashlib.sha256(encoded).hexdigest()
        row.ciphertext_version = int(row.ciphertext_version or 0) + 1
        row.ciphertext_updated_at = now
        self._audit(
            user.id,
            int(row.owner_tenant_id),
            action="ciphertext_upload",
            target=str(row.id),
            detail={
                "version": int(row.ciphertext_version),
                "bytes": len(encoded),
                "sha256": row.ciphertext_sha256,
            },
        )
        await self.db.commit()
        await self.db.refresh(row)
        return {"ok": True, "contract": serialize_contract(row)}

    # ── 能力令牌颁发 / 校验 ───────────────────────────────────────────
    async def issue_capability(
        self,
        user: User,
        contract_id: str,
        *,
        ttl_seconds: int = DEFAULT_SHARE_CAPABILITY_TTL,
        device_id: str | None = None,
        scopes: Iterable[str] | None = None,
    ) -> dict[str, Any]:
        row = await self._contract_for_side(contract_id, user, "grantee")
        await self._require_member(user, int(row.grantee_tenant_id))
        status = effective_status(row)
        if status != "active":
            raise HTTPException(status_code=409, detail=f"共享合同当前状态为 {status}，不能签发能力令牌")
        if ttl_seconds < 1 or ttl_seconds > MAX_SHARE_CAPABILITY_TTL:
            raise HTTPException(
                status_code=422,
                detail=f"ttl_seconds 必须在 1..{MAX_SHARE_CAPABILITY_TTL} 之间",
            )
        await self._require_contract_clearance(int(user.id), row)
        contract_scopes = list(row.scopes or [])
        requested = list(scopes) if scopes is not None else contract_scopes
        if not requested:
            raise HTTPException(status_code=422, detail="scopes 不能为空")
        normalized = list(normalize_scopes(requested))
        extra = [item for item in normalized if item not in contract_scopes]
        if extra:
            raise HTTPException(
                status_code=403,
                detail=f"请求的共享 scope 超出合同范围：{', '.join(extra)}",
            )
        token_scopes = tuple(SHARE_CAPABILITY_PREFIX_SCOPES[item] for item in normalized)
        issued = await CapabilityService(self.db).issue(
            user=user,
            tenant_id=int(row.grantee_tenant_id),
            scopes=token_scopes,
            audience=SHARE_CAPABILITY_AUDIENCE,
            ttl_seconds=int(ttl_seconds),
            device_id=device_id,
            act=[{"type": "share_contract", "id": str(row.id)}],
            created_by=user.id,
            meta={
                "contract_id": str(row.id),
                "key_version": int(row.key_version or 0),
                "mode": row.mode,
                "owner_tenant_id": int(row.owner_tenant_id),
            },
        )
        self._audit(
            user.id,
            int(row.grantee_tenant_id),
            action="capability_issue",
            target=str(row.id),
            detail={
                "jti": issued.jti,
                "scopes": list(token_scopes),
                "key_version": int(row.key_version or 0),
                "mode": row.mode,
                "device_id": device_id,
                "expires_at": issued.expires_at.isoformat(),
            },
        )
        await self.db.commit()
        caps = mode_capabilities(row.mode)
        return {
            "token": issued.token,
            "jti": issued.jti,
            "expires_at": issued.expires_at.isoformat(),
            "contract_id": str(row.id),
            "mode": row.mode,
            "key_version": int(row.key_version or 0),
            "scopes": list(token_scopes),
            "capabilities": caps,
            "degraded": list(caps["degraded"]),
            "notice": caps["notice"],
            "recall_notice": caps["recall_notice"],
        }

    async def verify_capability(
        self,
        token: str | None,
        contract_id: str,
        *,
        permission: str = "read",
    ) -> tuple[CapabilityContext, ShareContract]:
        row = await self._load_contract(contract_id)
        if permission not in ("read", "write"):
            raise HTTPException(status_code=403, detail="不支持的共享权限")
        required_scope = SHARE_CAPABILITY_PREFIX_SCOPES[permission]
        ctx = await CapabilityService(self.db).verify(
            token or "",
            audience=SHARE_CAPABILITY_AUDIENCE,
            required_scopes=(required_scope,),
        )
        meta = ctx.grant.meta or {}
        if str(meta.get("contract_id") or "") != str(row.id):
            raise HTTPException(status_code=403, detail="能力令牌与共享合同不匹配")
        if ctx.tenant_id is None or int(ctx.tenant_id) != int(row.grantee_tenant_id):
            raise HTTPException(status_code=403, detail="能力令牌租户与共享合同不匹配")
        act_items = tuple(dict(item) for item in (ctx.act or ()))
        if {"type": "share_contract", "id": str(row.id)} not in act_items:
            raise HTTPException(status_code=403, detail="能力令牌缺少共享合同委托声明")
        status = effective_status(row)
        if status != "active":
            raise HTTPException(status_code=403, detail=f"共享合同未生效或已失效（{status}）")
        if int(meta.get("key_version") or 0) != int(row.key_version or 0):
            raise HTTPException(status_code=403, detail="共享密钥已轮换，请重新签发能力令牌")
        return ctx, row

    async def access_artifact(
        self, token: str | None, contract_id: str
    ) -> dict[str, Any]:
        ctx, row = await self.verify_capability(token, contract_id, permission="read")
        await self._require_contract_clearance(int(ctx.user_id), row)
        artifact, workspace, _path = await self._load_artifact_for_contract(row)
        caps = mode_capabilities(row.mode)
        self._audit(
            ctx.user_id,
            int(row.grantee_tenant_id),
            action="artifact_metadata",
            target=str(row.id),
            detail={
                "artifact_id": str(artifact.id),
                "sha256": artifact.sha256,
                "size": int(artifact.size or 0),
                "key_version": int(row.key_version or 0),
            },
        )
        await self.db.commit()
        return {
            "contract_id": str(row.id),
            "resource_type": "artifact",
            "artifact": {
                "id": str(artifact.id),
                "title": artifact.title or artifact.path,
                "path": artifact.path,
                "kind": artifact.kind,
                "size": int(artifact.size or 0),
                "sha256": artifact.sha256,
                "workspace_id": str(artifact.workspace_id),
                "created_at": _iso(artifact.created_at),
            },
            "mode": row.mode,
            "scopes": list(row.scopes or []),
            "key_version": int(row.key_version or 0),
            "capabilities": caps,
            "degraded": list(caps["degraded"]),
            "degraded_reasons": dict(caps["degraded_reasons"]),
            "notice": caps["notice"],
            "recall_notice": caps["recall_notice"],
            "content_endpoint": f"/api/share/access/contracts/{row.id}/artifact/content",
        }

    async def access_artifact_content(
        self, token: str | None, contract_id: str
    ) -> tuple[Any, Artifact]:
        ctx, row = await self.verify_capability(token, contract_id, permission="read")
        await self._require_contract_clearance(int(ctx.user_id), row)
        artifact, _workspace, path = await self._load_artifact_for_contract(row)
        self._audit(
            ctx.user_id,
            int(row.grantee_tenant_id),
            action="artifact_content_fetch",
            target=str(row.id),
            detail={
                "artifact_id": str(artifact.id),
                "bytes": int(artifact.size or 0),
                "key_version": int(row.key_version or 0),
            },
        )
        await self.db.commit()
        return path, artifact

    async def access_project(
        self, token: str | None, contract_id: str
    ) -> dict[str, Any]:
        ctx, row = await self.verify_capability(token, contract_id, permission="read")
        if row.resource_type != "project":
            raise HTTPException(status_code=409, detail="该合同不是项目共享合同")
        if row.mode != "trusted_local_node":
            raise HTTPException(
                status_code=409,
                detail="e2ee_space 项目合同仅提供不透明密文快照，不能读取实时项目数据；请使用 key/content 端点",
            )
        await self._require_contract_clearance(int(ctx.user_id), row)
        workspace = await self._contract_workspace(row)
        if workspace is None:
            raise HTTPException(status_code=404, detail="共享项目不存在或已归档")
        previous = current_rls_context()
        await activate_rls_tenant(self.db, int(row.owner_tenant_id), bypass=True)
        try:
            state_row = await self.db.get(PaProjectState, workspace.id)
            state = dict(state_row.state or {}) if state_row is not None else {}
            revision = int(state_row.revision or 0) if state_row is not None else 0
            updated_at = _iso(state_row.updated_at) if state_row is not None else None
            brief = await build_project_brief(
                self.db, workspace.id, workspace=workspace
            )
        finally:
            await activate_rls_tenant(self.db, previous[0], bypass=previous[1])
        from src.pa.understanding_service import load_active_fresh_claims  # noqa: PLC0415

        understanding_items = await load_active_fresh_claims(
            self.db, workspace, limit=5
        )
        understanding_payload = [
            {
                "id": str(claim.id),
                "kind": claim.kind,
                "text": claim.text,
                "scope": dict(claim.scope or {}),
                "verification": claim.verification,
            }
            for claim, _info in understanding_items
        ]
        caps = mode_capabilities(row.mode)
        self._audit(
            ctx.user_id,
            int(row.grantee_tenant_id),
            action="project_read",
            target=str(row.id),
            detail={
                "project_id": str(workspace.id),
                "revision": revision,
                "key_version": int(row.key_version or 0),
                "brief_chars": len(str(brief.get("text") or "")),
                "brief_truncated": bool(brief.get("truncated")),
                "understanding_count": len(understanding_payload),
            },
        )
        await self.db.commit()
        return {
            "contract_id": str(row.id),
            "resource_type": "project",
            "project": {
                "id": str(workspace.id),
                "name": workspace.name,
                "slug": workspace.slug or "",
                "revision": revision,
                "updated_at": updated_at,
            },
            "brief": {
                "text": str(brief.get("text") or ""),
                "revision": int(brief.get("revision") or 0),
                "sections": dict(brief.get("sections") or {}),
                "truncated": bool(brief.get("truncated")),
            },
            "state": self._public_project_state(state),
            "understanding": understanding_payload,
            "collaboration": await self._collaboration_snapshot(row.id),
            "disputes": await self._dispute_snapshot(row.id),
            "mode": row.mode,
            "scopes": list(row.scopes or []),
            "key_version": int(row.key_version or 0),
            "capabilities": caps,
            "degraded": list(caps["degraded"]),
            "degraded_reasons": dict(caps["degraded_reasons"]),
            "notice": caps["notice"],
            "recall_notice": caps["recall_notice"],
        }

    async def access_memory(
        self, token: str | None, contract_id: str
    ) -> dict[str, Any]:
        """只读共享快照：仅当前有效、可信、未污染、user_core 的记忆；不含证据/来源细节。"""
        ctx, row = await self.verify_capability(token, contract_id, permission="read")
        if row.resource_type != "memory":
            raise HTTPException(status_code=409, detail="该合同不是记忆共享合同")
        await self._require_contract_clearance(int(ctx.user_id), row)
        meta = dict(row.meta or {})
        selected_ids = (
            [str(item) for item in (meta.get("memory_ids") or [])]
            if meta.get("memory_scope") == "selected"
            else []
        )
        previous = current_rls_context()
        await activate_rls_tenant(self.db, int(row.owner_tenant_id), bypass=True)
        try:
            now = _now()
            conds = [
                PersonalMemoryItem.tenant_id == int(row.owner_tenant_id),
                PersonalMemoryItem.status == "active",
                PersonalMemoryItem.trust_level == "trusted",
                PersonalMemoryItem.tainted.is_(False),
                PersonalMemoryItem.space == "user_core",
                or_(
                    PersonalMemoryItem.valid_until.is_(None),
                    PersonalMemoryItem.valid_until > now,
                ),
            ]
            if selected_ids:
                conds.append(PersonalMemoryItem.id.in_(selected_ids))
            rows = (
                await self.db.execute(
                    select(PersonalMemoryItem)
                    .where(*conds)
                    .order_by(
                        PersonalMemoryItem.pinned.desc(),
                        PersonalMemoryItem.certified.desc(),
                        PersonalMemoryItem.importance.desc(),
                        PersonalMemoryItem.updated_at.desc(),
                        PersonalMemoryItem.id.asc(),
                    )
                    .limit(MEMORY_SHARE_MAX_ITEMS + 1)
                )
            ).scalars().all()
        finally:
            await activate_rls_tenant(self.db, previous[0], bypass=previous[1])
        truncated = len(rows) > MEMORY_SHARE_MAX_ITEMS
        rows = rows[:MEMORY_SHARE_MAX_ITEMS]
        items = [
            {
                "id": item.id,
                "memory_type": item.memory_type,
                "text": self._clip(item.text, 1000),
                "summary": self._clip(item.summary, 300) if item.summary else None,
                "space": item.space,
                "pinned": bool(item.pinned),
                "certified": bool(item.certified),
                "updated_at": _iso(item.updated_at),
            }
            for item in rows
        ]
        caps = mode_capabilities(row.mode)
        self._audit(
            ctx.user_id,
            int(row.grantee_tenant_id),
            action="memory_read",
            target=str(row.id),
            detail={
                "item_count": len(items),
                "truncated": truncated,
                "memory_scope": meta.get("memory_scope") or "all_user_core",
                "key_version": int(row.key_version or 0),
            },
        )
        await self.db.commit()
        return {
            "contract_id": str(row.id),
            "resource_type": "memory",
            "memory": {
                "scope": meta.get("memory_scope") or "all_user_core",
                "count": len(items),
                "truncated": truncated,
                "items": items,
            },
            "mode": row.mode,
            "scopes": list(row.scopes or []),
            "key_version": int(row.key_version or 0),
            "capabilities": caps,
            "degraded": list(caps["degraded"]),
            "degraded_reasons": dict(caps["degraded_reasons"]),
            "notice": caps["notice"],
            "recall_notice": caps["recall_notice"],
        }

    async def access_agent_task(
        self, token: str | None, contract_id: str
    ) -> dict[str, Any]:
        ctx, row = await self.verify_capability(token, contract_id, permission="read")
        if row.resource_type != "agent_task":
            raise HTTPException(status_code=409, detail="该合同不是任务共享合同")
        await self._require_contract_clearance(int(ctx.user_id), row)
        task = await self._contract_task(row)
        if task is None:
            raise HTTPException(status_code=404, detail="共享任务不存在")
        previous = current_rls_context()
        await activate_rls_tenant(self.db, int(row.owner_tenant_id), bypass=True)
        try:
            latest = (
                await self.db.execute(
                    select(PaTaskReport)
                    .where(
                        PaTaskReport.task_id == task.id,
                        PaTaskReport.source != "adapter",
                    )
                    .order_by(PaTaskReport.created_at.desc(), PaTaskReport.id.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            evidence_rows = (
                await self.db.execute(
                    select(PaEvidence)
                    .where(PaEvidence.task_id == task.id)
                    .order_by(PaEvidence.created_at.desc())
                    .limit(5)
                )
            ).scalars().all()
            attention_rows = (
                await self.db.execute(
                    select(PaAttention)
                    .where(
                        PaAttention.task_id == task.id,
                        PaAttention.status == "pending",
                    )
                    .order_by(PaAttention.created_at.asc())
                    .limit(5)
                )
            ).scalars().all()
        finally:
            await activate_rls_tenant(self.db, previous[0], bypass=previous[1])
        caps = mode_capabilities(row.mode)
        self._audit(
            ctx.user_id,
            int(row.grantee_tenant_id),
            action="agent_task_read",
            target=str(row.id),
            detail={
                "task_id": str(task.id),
                "stage": task.stage,
                "key_version": int(row.key_version or 0),
            },
        )
        await self.db.commit()
        return {
            "contract_id": str(row.id),
            "resource_type": "agent_task",
            "task": {
                "id": str(task.id),
                "title": task.title,
                "stage": task.stage,
                "created_at": _iso(task.created_at),
                "updated_at": _iso(task.updated_at),
                "ended_at": _iso(task.ended_at),
            },
            "latest_report": (
                None
                if latest is None
                else {
                    "state": latest.state,
                    "summary": self._clip(latest.summary, 1000),
                    "next_action": (
                        self._clip(latest.next_action, 300)
                        if latest.next_action
                        else None
                    ),
                    "source": latest.source,
                    "created_at": _iso(latest.created_at),
                }
            ),
            "evidence": [
                {
                    "kind": ev.kind,
                    "summary": self._clip(ev.summary, 300),
                    "hash": ev.hash,
                    "created_at": _iso(ev.created_at),
                }
                for ev in evidence_rows
            ],
            "attention": [
                {
                    "kind": att.kind,
                    "human_action": self._clip(att.human_action, 300),
                    "status": att.status,
                    "created_at": _iso(att.created_at),
                }
                for att in attention_rows
            ],
            "collaboration": await self._collaboration_snapshot(row.id),
            "disputes": await self._dispute_snapshot(row.id),
            "mode": row.mode,
            "scopes": list(row.scopes or []),
            "key_version": int(row.key_version or 0),
            "capabilities": caps,
            "degraded": list(caps["degraded"]),
            "degraded_reasons": dict(caps["degraded_reasons"]),
            "notice": caps["notice"],
            "recall_notice": caps["recall_notice"],
        }

    async def access_key(self, token: str | None, contract_id: str) -> dict[str, Any]:
        ctx, row = await self.verify_capability(token, contract_id, permission="read")
        await self._require_contract_clearance(int(ctx.user_id), row)
        key_row = await self._current_key(row.id, int(row.key_version or 0))
        if key_row.revoked_at is not None:
            raise HTTPException(status_code=403, detail="共享密钥已撤销")
        caps = mode_capabilities(row.mode)
        self._audit(
            ctx.user_id,
            int(row.grantee_tenant_id),
            action="key_fetch",
            target=str(row.id),
            detail={"mode": row.mode, "key_version": int(row.key_version or 0)},
        )
        await self.db.commit()
        base = {
            "contract_id": str(row.id),
            "mode": row.mode,
            "key_version": int(key_row.version),
            "wrap_scheme": key_row.wrap_scheme,
            "capabilities": caps,
            "degraded": list(caps["degraded"]),
            "degraded_reasons": dict(caps["degraded_reasons"]),
            "notice": caps["notice"],
            "recall_notice": caps["recall_notice"],
            "synced_plaintext_recallable": False,
            "owner_tenant_id": int(row.owner_tenant_id),
            "grantee_tenant_id": int(row.grantee_tenant_id),
            "resource_type": row.resource_type,
            "resource_id": row.resource_id,
            "scopes": list(row.scopes or []),
        }
        if row.mode == "trusted_local_node":
            try:
                raw = await keywrap.unwrap_share_key(
                    self.db,
                    tenant_id=int(row.grantee_tenant_id),
                    contract_id=str(row.id),
                    version=int(key_row.version),
                    wrapped_key=key_row.wrapped_key,
                    recipient_key_version=int(key_row.recipient_key_version or 1),
                )
            except ValueError as exc:
                raise HTTPException(status_code=500, detail=str(exc)) from exc
            return {
                **base,
                "share_key": base64.b64encode(raw).decode("ascii"),
                "key_encoding": "base64",
                "opaque": False,
            }
        return {
            **base,
            "wrapped_key": key_row.wrapped_key,
            "opaque": True,
        }

    async def access_content(self, token: str | None, contract_id: str) -> dict[str, Any]:
        ctx, row = await self.verify_capability(token, contract_id, permission="read")
        await self._require_contract_clearance(int(ctx.user_id), row)
        if row.mode != "e2ee_space":
            raise HTTPException(
                status_code=409,
                detail="可信本地节点模式直接通过共享知识库权限访问，不使用 e2ee 密文载荷",
            )
        if row.ciphertext is None:
            raise HTTPException(status_code=404, detail="共享合同尚未上传密文载荷")
        caps = mode_capabilities(row.mode)
        self._audit(
            ctx.user_id,
            int(row.grantee_tenant_id),
            action="content_fetch",
            target=str(row.id),
            detail={
                "mode": row.mode,
                "content_version": int(row.ciphertext_version or 0),
                "bytes": len(row.ciphertext.encode("utf-8")),
            },
        )
        await self.db.commit()
        return {
            "contract_id": str(row.id),
            "mode": row.mode,
            "content_version": int(row.ciphertext_version or 0),
            "ciphertext": row.ciphertext,
            "ciphertext_sha256": row.ciphertext_sha256,
            "bytes": len(row.ciphertext.encode("utf-8")),
            "updated_at": _iso(row.ciphertext_updated_at),
            "key_version": int(row.key_version or 0),
            "capabilities": caps,
            "degraded": list(caps["degraded"]),
            "degraded_reasons": dict(caps["degraded_reasons"]),
            "notice": caps["notice"],
            "recall_notice": caps["recall_notice"],
            "synced_plaintext_recallable": False,
        }
