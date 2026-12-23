"""确定性授权策略层：密级/clearance 强制条件与租户能力包。

PermissionService / AuthzService 的最终判权经由这里执行，规则集中、可测试、
默认拒绝；后续如需 Cedar/OPA 等外部策略引擎，替换 `policy_engine` 实现即可，
调用方不直接散落角色/密级字符串比较。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Protocol

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.models import TenantMember, TenantRole

CLASSIFICATIONS = ("public", "internal", "confidential", "restricted")
CLASSIFICATION_RANK = {name: index for index, name in enumerate(CLASSIFICATIONS)}
DEFAULT_CLASSIFICATION = "internal"
DEFAULT_CLEARANCE = "internal"

# 租户能力包：角色只决定默认能力，自定义角色可追加显式子集。
CAP_KB_READ_ALL = "kb.read_all"
CAP_KB_WRITE_ALL = "kb.write_all"
CAP_KB_MANAGE_ALL = "kb.manage_all"
CAP_MEMBERS_MANAGE = "members.manage"
CAP_SETTINGS_MANAGE = "settings.manage"
CAP_ACL_MANAGE = "acl.manage"
CAP_SHARES_MANAGE = "shares.manage"
CAP_BREAK_GLASS_APPROVE = "break_glass.approve"
TENANT_CAPABILITIES = (
    CAP_KB_READ_ALL,
    CAP_KB_WRITE_ALL,
    CAP_KB_MANAGE_ALL,
    CAP_MEMBERS_MANAGE,
    CAP_SETTINGS_MANAGE,
    CAP_ACL_MANAGE,
    CAP_SHARES_MANAGE,
    CAP_BREAK_GLASS_APPROVE,
)
_BUILTIN_OWNER_CAPABILITIES = frozenset(TENANT_CAPABILITIES)
BUILTIN_ROLE_CAPABILITIES = {
    "owner": _BUILTIN_OWNER_CAPABILITIES,
    "admin": _BUILTIN_OWNER_CAPABILITIES,
    "member": frozenset(),
}


def normalize_classification(value: str | None) -> str:
    name = (value or "").strip().lower()
    if name not in CLASSIFICATION_RANK:
        raise ValueError(
            "密级只能是 public / internal / confidential / restricted"
        )
    return name


def normalize_capabilities(values: Iterable[str] | None) -> tuple[str, ...]:
    out: list[str] = []
    for raw in values or ():
        name = str(raw or "").strip()
        if name not in TENANT_CAPABILITIES:
            raise ValueError(f"不支持的能力：{name or '(空)'}")
        if name not in out:
            out.append(name)
    return tuple(sorted(out))


def classification_rank(value: str | None) -> int:
    """未知/空密级按最高密级处理（fail closed）。"""
    name = (value or "").strip().lower()
    if not name:
        return CLASSIFICATION_RANK[DEFAULT_CLASSIFICATION]
    return CLASSIFICATION_RANK.get(name, len(CLASSIFICATIONS) - 1)


def clearance_rank(value: str | None) -> int:
    """未知/空 clearance 按无权限处理（fail closed）。"""
    name = (value or "").strip().lower()
    if not name:
        return CLASSIFICATION_RANK[DEFAULT_CLEARANCE]
    return CLASSIFICATION_RANK.get(name, -1)


def max_classification(*levels: str | None) -> str:
    present = [
        (value or "").strip().lower()
        for value in levels
        if value is not None and str(value).strip()
    ]
    if not present:
        return DEFAULT_CLASSIFICATION
    best = max(present, key=classification_rank)
    return best if best in CLASSIFICATION_RANK else "restricted"


class PolicyEngine(Protocol):
    def clearance_allows(
        self, clearance: str | None, classification: str | None
    ) -> bool: ...

    def capabilities_for(
        self, role: str | None, extra: Iterable[str] | None = None
    ) -> frozenset[str]: ...


class DefaultPolicyEngine:
    def clearance_allows(
        self, clearance: str | None, classification: str | None
    ) -> bool:
        return clearance_rank(clearance) >= classification_rank(classification)

    def capabilities_for(
        self, role: str | None, extra: Iterable[str] | None = None
    ) -> frozenset[str]:
        name = (role or "member").strip().lower()
        caps = set(BUILTIN_ROLE_CAPABILITIES.get(name, frozenset()))
        for raw in extra or ():
            cap = str(raw or "").strip()
            if cap in TENANT_CAPABILITIES:
                caps.add(cap)
        return frozenset(caps)


policy_engine: PolicyEngine = DefaultPolicyEngine()


@dataclass(frozen=True)
class TenantActor:
    user_id: int
    tenant_id: int
    role: str
    clearance: str
    capabilities: frozenset[str]


async def load_tenant_actor(
    db: AsyncSession, user_id: int, tenant_id: int
) -> TenantActor | None:
    row = (
        await db.execute(
            select(TenantMember, TenantRole.permissions)
            .outerjoin(TenantRole, TenantRole.id == TenantMember.custom_role_id)
            .where(
                TenantMember.user_id == int(user_id),
                TenantMember.tenant_id == int(tenant_id),
            )
        )
    ).first()
    if row is None:
        return None
    member, extra_permissions = row
    return TenantActor(
        user_id=int(user_id),
        tenant_id=int(tenant_id),
        role=member.role or "member",
        clearance=member.clearance or DEFAULT_CLEARANCE,
        capabilities=policy_engine.capabilities_for(member.role, extra_permissions),
    )


async def tenant_has_capability(
    db: AsyncSession, user_id: int, tenant_id: int, capability: str
) -> bool:
    actor = await load_tenant_actor(db, user_id, tenant_id)
    return actor is not None and capability in actor.capabilities


async def actor_clearance(
    db: AsyncSession, user_id: int, tenant_id: int | None
) -> str:
    """成员按自己的 clearance；非成员（如 break-glass 平台管理员）按最低默认。"""
    if tenant_id is None:
        return DEFAULT_CLEARANCE
    value = await db.scalar(
        select(TenantMember.clearance).where(
            TenantMember.user_id == int(user_id),
            TenantMember.tenant_id == int(tenant_id),
        )
    )
    return value or DEFAULT_CLEARANCE
