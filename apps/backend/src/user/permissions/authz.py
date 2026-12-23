"""统一授权服务：关系图（ReBAC-lite）+ 组 + break-glass。

本模块是权限判定的单一入口；调用方必须在最终解析/消费边界调用 check/visible，
不得直接手写权限 SQL。资源归属、上级继承等业务条件由调用方先准备并传入
tenant_id / resource_id；这里只负责主体、关系、过期与临时授权。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import delete, func, or_, select, tuple_, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.models import (
    AuthzGroup,
    AuthzGroupMember,
    AuthzRelation,
    BreakGlassRequest,
    Database,
    Tenant,
    TenantMember,
    User,
)
from src.user.auth.service import is_admin

RELATIONS = ("read", "write", "manage", "owner")
RELATION_RANK = {"read": 1, "write": 2, "manage": 3, "owner": 4}
SUBJECT_TYPES = ("user", "group")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def relations_for(permission: str) -> tuple[str, ...]:
    if permission not in RELATION_RANK:
        raise ValueError(f"未知权限：{permission}")
    floor = RELATION_RANK[permission]
    return tuple(rel for rel, rank in RELATION_RANK.items() if rank >= floor)


async def purge_resource_relations(
    db: AsyncSession,
    *,
    tenant_id: int | None,
    resource_type: str,
    resource_ids: list[str],
) -> int:
    """资源被删除时清理其 relation 行并递增 acl_epoch（不 commit，由调用方事务提交）。"""
    ids = [str(item) for item in resource_ids if item is not None]
    if tenant_id is None or not ids:
        return 0
    result = await db.execute(
        delete(AuthzRelation).where(
            AuthzRelation.tenant_id == int(tenant_id),
            AuthzRelation.resource_type == resource_type,
            AuthzRelation.resource_id.in_(ids),
        )
    )
    count = int(result.rowcount or 0)
    if count > 0:
        await db.execute(
            update(Tenant)
            .where(Tenant.id == int(tenant_id))
            .values(acl_epoch=func.coalesce(Tenant.acl_epoch, 0) + 1)
        )
    return count


class AuthzService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def _touch_acl_epoch(self, tenant_id: int) -> None:
        await self.db.execute(
            update(Tenant)
            .where(Tenant.id == tenant_id)
            .values(acl_epoch=func.coalesce(Tenant.acl_epoch, 0) + 1)
        )

    async def bump_acl_epoch(self, tenant_id: int) -> None:
        await self._touch_acl_epoch(tenant_id)
        await self.db.commit()

    # ── 主体解析 ────────────────────────────────────────────────────────
    async def is_tenant_member(self, user_id: int, tenant_id: int) -> bool:
        row = await self.db.scalar(
            select(TenantMember.id).where(
                TenantMember.tenant_id == tenant_id,
                TenantMember.user_id == user_id,
            )
        )
        return row is not None

    async def _active_scope_matches(self, user_id: int, tenant_id: int) -> bool:
        """数据面权限只在活动租户上下文中生效（活动租户来自会话 tid/当前上下文）。

        成员事实仍可跨租户存在（用于租户列表/切换）；未切换过去时，其它租户资源
        只有显式 break-glass（只读）或用户直接授权路径可达。
        """
        user = await self.db.get(User, user_id)
        if user is None or user.tenant_id is None:
            return False
        return int(user.tenant_id) == int(tenant_id)

    async def group_ids_for(self, tenant_id: int, user_id: int) -> list[str]:
        rows = (
            await self.db.execute(
                select(AuthzGroupMember.group_id)
                .join(AuthzGroup, AuthzGroup.id == AuthzGroupMember.group_id)
                .where(
                    AuthzGroup.tenant_id == tenant_id,
                    AuthzGroupMember.user_id == user_id,
                )
            )
        ).scalars().all()
        return [str(gid) for gid in rows]

    async def _subjects(self, tenant_id: int, user_id: int) -> list[tuple[str, str]]:
        subjects = [("user", str(user_id))]
        subjects.extend(("group", gid) for gid in await self.group_ids_for(tenant_id, user_id))
        return subjects

    # ── 关系图 CRUD ─────────────────────────────────────────────────────
    @staticmethod
    def serialize_relation(row: AuthzRelation) -> dict[str, Any]:
        return {
            "id": str(row.id),
            "tenant_id": row.tenant_id,
            "resource_type": row.resource_type,
            "resource_id": row.resource_id,
            "relation": row.relation,
            "subject_type": row.subject_type,
            "subject_id": row.subject_id,
            "condition": row.condition or {},
            "expires_at": row.expires_at.isoformat() if row.expires_at else None,
            "created_by": row.created_by,
            "created_at": row.created_at.isoformat() if row.created_at else None,
        }

    async def grant(
        self,
        *,
        tenant_id: int,
        resource_type: str,
        resource_id: str,
        relation: str,
        subject_type: str,
        subject_id: Any,
        created_by: int | None = None,
        expires_at: datetime | None = None,
        condition: dict[str, Any] | None = None,
    ) -> AuthzRelation:
        if relation not in RELATIONS:
            raise HTTPException(status_code=422, detail=f"不支持的权限关系：{relation}")
        if subject_type not in SUBJECT_TYPES:
            raise HTTPException(status_code=422, detail=f"不支持的主体类型：{subject_type}")
        res_type = (resource_type or "").strip()
        res_id = str(resource_id or "").strip()
        if not res_type or not res_id:
            raise HTTPException(status_code=422, detail="资源类型与资源 ID 不能为空")
        sid = str(subject_id)
        if subject_type == "user":
            try:
                uid = int(sid)
            except (TypeError, ValueError) as exc:
                raise HTTPException(status_code=422, detail="用户主体 ID 不合法") from exc
            user = await self.db.get(User, uid)
            if user is None:
                raise HTTPException(status_code=404, detail="授权用户不存在")
            sid = str(uid)
        else:
            try:
                gid = UUID(sid)
            except (TypeError, ValueError) as exc:
                raise HTTPException(status_code=422, detail="组主体 ID 不合法") from exc
            group = await self.db.get(AuthzGroup, gid)
            if group is None or group.tenant_id != tenant_id:
                raise HTTPException(status_code=404, detail="授权组不存在")
            sid = str(gid)
        row = (
            await self.db.execute(
                select(AuthzRelation).where(
                    AuthzRelation.tenant_id == tenant_id,
                    AuthzRelation.resource_type == res_type,
                    AuthzRelation.resource_id == res_id,
                    AuthzRelation.relation == relation,
                    AuthzRelation.subject_type == subject_type,
                    AuthzRelation.subject_id == sid,
                )
            )
        ).scalar_one_or_none()
        if row is None:
            row = AuthzRelation(
                tenant_id=tenant_id,
                resource_type=res_type,
                resource_id=res_id,
                relation=relation,
                subject_type=subject_type,
                subject_id=sid,
                created_by=created_by,
            )
            self.db.add(row)
        row.condition = dict(condition or {})
        row.expires_at = expires_at
        if created_by is not None:
            row.created_by = created_by
        await self._touch_acl_epoch(tenant_id)
        await self.db.commit()
        await self.db.refresh(row)
        return row

    async def revoke(
        self,
        *,
        tenant_id: int,
        resource_type: str,
        resource_id: str,
        relation: str | None = None,
        subject_type: str | None = None,
        subject_id: Any = None,
    ) -> int:
        conds = [
            AuthzRelation.tenant_id == tenant_id,
            AuthzRelation.resource_type == resource_type,
            AuthzRelation.resource_id == str(resource_id),
        ]
        if relation is not None:
            conds.append(AuthzRelation.relation == relation)
        if subject_type is not None:
            conds.append(AuthzRelation.subject_type == subject_type)
        if subject_id is not None:
            conds.append(AuthzRelation.subject_id == str(subject_id))
        result = await self.db.execute(delete(AuthzRelation).where(*conds))
        if int(result.rowcount or 0) > 0:
            await self._touch_acl_epoch(tenant_id)
        await self.db.commit()
        return int(result.rowcount or 0)

    async def list_grants(
        self, tenant_id: int, resource_type: str, resource_id: str
    ) -> list[AuthzRelation]:
        return list(
            (
                await self.db.execute(
                    select(AuthzRelation)
                    .where(
                        AuthzRelation.tenant_id == tenant_id,
                        AuthzRelation.resource_type == resource_type,
                        AuthzRelation.resource_id == str(resource_id),
                    )
                    .order_by(AuthzRelation.created_at.asc())
                )
            ).scalars().all()
        )

    # ── 判定 ───────────────────────────────────────────────────────────
    async def check(
        self,
        *,
        user_id: int,
        tenant_id: int,
        resource_type: str,
        resource_id: str,
        permission: str = "read",
    ) -> bool:
        allowed_relations = relations_for(permission)
        member = (
            await self.is_tenant_member(user_id, tenant_id)
            and await self._active_scope_matches(user_id, tenant_id)
        )
        if not member:
            if permission == "read":
                return await self.active_break_glass(
                    user_id=user_id,
                    tenant_id=tenant_id,
                    resource_type=resource_type,
                    resource_id=resource_id,
                )
            return False
        subjects = await self._subjects(tenant_id, user_id)
        now = _now()
        row = (
            await self.db.execute(
                select(AuthzRelation.id)
                .where(
                    AuthzRelation.tenant_id == tenant_id,
                    AuthzRelation.resource_type == resource_type,
                    AuthzRelation.resource_id == str(resource_id),
                    AuthzRelation.relation.in_(allowed_relations),
                    tuple_(AuthzRelation.subject_type, AuthzRelation.subject_id).in_(subjects),
                    or_(
                        AuthzRelation.expires_at.is_(None),
                        AuthzRelation.expires_at > now,
                    ),
                )
                .limit(1)
            )
        ).scalar_one_or_none()
        if row is not None:
            return True
        if permission == "read":
            return await self.active_break_glass(
                user_id=user_id,
                tenant_id=tenant_id,
                resource_type=resource_type,
                resource_id=resource_id,
            )
        return False

    async def visible_resource_ids(
        self,
        *,
        user_id: int,
        tenant_id: int,
        resource_type: str,
        permission: str = "read",
    ) -> set[str] | None:
        """返回可见资源 ID 集合；None 表示不受资源级过滤限制（如租户级 break-glass）。"""
        allowed_relations = relations_for(permission)
        member = (
            await self.is_tenant_member(user_id, tenant_id)
            and await self._active_scope_matches(user_id, tenant_id)
        )
        granted: set[str] = set()
        if member:
            subjects = await self._subjects(tenant_id, user_id)
            now = _now()
            rows = (
                await self.db.execute(
                    select(AuthzRelation.resource_id)
                    .where(
                        AuthzRelation.tenant_id == tenant_id,
                        AuthzRelation.resource_type == resource_type,
                        AuthzRelation.relation.in_(allowed_relations),
                        tuple_(AuthzRelation.subject_type, AuthzRelation.subject_id).in_(subjects),
                        or_(
                            AuthzRelation.expires_at.is_(None),
                            AuthzRelation.expires_at > now,
                        ),
                    )
                )
            ).scalars().all()
            granted = {str(item) for item in rows}
        if permission == "read":
            unrestricted, scoped = await self._break_glass_scope(
                user_id=user_id, tenant_id=tenant_id, resource_type=resource_type
            )
            if unrestricted:
                return None
            granted |= scoped
        if not member and permission != "read":
            return set()
        return granted

    # ── 组 ─────────────────────────────────────────────────────────────
    async def create_group(
        self, *, tenant_id: int, name: str, created_by: int | None = None
    ) -> AuthzGroup:
        cleaned = (name or "").strip()[:120]
        if not cleaned:
            raise HTTPException(status_code=422, detail="组名不能为空")
        existing = (
            await self.db.execute(
                select(AuthzGroup).where(
                    AuthzGroup.tenant_id == tenant_id, AuthzGroup.name == cleaned
                )
            )
        ).scalar_one_or_none()
        if existing is not None:
            raise HTTPException(status_code=409, detail=f"组已存在：{cleaned}")
        row = AuthzGroup(tenant_id=tenant_id, name=cleaned, created_by=created_by)
        self.db.add(row)
        await self.db.commit()
        await self.db.refresh(row)
        return row

    async def add_group_member(
        self, *, tenant_id: int, group_id: str | UUID, user_id: int
    ) -> bool:
        gid = group_id if isinstance(group_id, UUID) else UUID(str(group_id))
        group = await self.db.get(AuthzGroup, gid)
        if group is None or group.tenant_id != tenant_id:
            raise HTTPException(status_code=404, detail="组不存在")
        if not await self.is_tenant_member(user_id, tenant_id):
            raise HTTPException(status_code=422, detail="用户不是该租户成员")
        existing = (
            await self.db.execute(
                select(AuthzGroupMember).where(
                    AuthzGroupMember.group_id == gid,
                    AuthzGroupMember.user_id == user_id,
                )
            )
        ).scalar_one_or_none()
        if existing is not None:
            return False
        self.db.add(AuthzGroupMember(group_id=gid, user_id=user_id))
        await self._touch_acl_epoch(tenant_id)
        await self.db.commit()
        return True

    async def remove_group_member(
        self, *, tenant_id: int, group_id: str | UUID, user_id: int
    ) -> bool:
        gid = group_id if isinstance(group_id, UUID) else UUID(str(group_id))
        group = await self.db.get(AuthzGroup, gid)
        if group is None or group.tenant_id != tenant_id:
            raise HTTPException(status_code=404, detail="组不存在")
        result = await self.db.execute(
            delete(AuthzGroupMember).where(
                AuthzGroupMember.group_id == gid,
                AuthzGroupMember.user_id == user_id,
            )
        )
        if result.rowcount:
            await self._touch_acl_epoch(tenant_id)
        await self.db.commit()
        return bool(result.rowcount)

    async def list_groups(self, tenant_id: int) -> list[dict[str, Any]]:
        groups = (
            await self.db.execute(
                select(AuthzGroup)
                .where(AuthzGroup.tenant_id == tenant_id)
                .order_by(AuthzGroup.name)
            )
        ).scalars().all()
        if not groups:
            return []
        gids = [g.id for g in groups]
        rows = (
            await self.db.execute(
                select(AuthzGroupMember.group_id, User.id, User.name)
                .join(User, User.id == AuthzGroupMember.user_id)
                .where(AuthzGroupMember.group_id.in_(gids))
                .order_by(User.name)
            )
        ).all()
        members_by_group: dict[Any, list[dict[str, Any]]] = {}
        for gid, uid, name in rows:
            members_by_group.setdefault(gid, []).append({"user_id": int(uid), "name": name})
        return [
            {
                "id": str(g.id),
                "tenant_id": int(g.tenant_id),
                "name": g.name,
                "members": members_by_group.get(g.id, []),
                "created_by": g.created_by,
                "created_at": g.created_at.isoformat() if g.created_at else None,
            }
            for g in groups
        ]

    async def delete_group(self, *, tenant_id: int, group_id: str | UUID) -> bool:
        gid = group_id if isinstance(group_id, UUID) else UUID(str(group_id))
        group = await self.db.get(AuthzGroup, gid)
        if group is None or group.tenant_id != tenant_id:
            raise HTTPException(status_code=404, detail="组不存在")
        await self.db.execute(
            delete(AuthzGroupMember).where(AuthzGroupMember.group_id == gid)
        )
        rel_result = await self.db.execute(
            delete(AuthzRelation).where(
                AuthzRelation.tenant_id == tenant_id,
                AuthzRelation.subject_type == "group",
                AuthzRelation.subject_id == str(gid),
            )
        )
        await self.db.delete(group)
        await self._touch_acl_epoch(tenant_id)
        await self.db.commit()
        return True

    # ── break-glass ────────────────────────────────────────────────────
    @staticmethod
    def serialize_break_glass(row: BreakGlassRequest) -> dict[str, Any]:
        return {
            "id": str(row.id),
            "tenant_id": row.tenant_id,
            "operator_user_id": row.operator_user_id,
            "scope_type": row.scope_type,
            "scope_id": row.scope_id,
            "reason": row.reason,
            "status": row.status,
            "approved_by": row.approved_by,
            "approved_at": row.approved_at.isoformat() if row.approved_at else None,
            "expires_at": row.expires_at.isoformat() if row.expires_at else None,
            "decision_note": row.decision_note,
            "created_at": row.created_at.isoformat() if row.created_at else None,
            "meta": row.meta or {},
        }

    async def request_break_glass(
        self,
        operator: User,
        *,
        tenant_id: int,
        reason: str,
        scope_type: str = "tenant",
        scope_id: str | None = None,
        duration_minutes: int = 60,
    ) -> BreakGlassRequest:
        if not is_admin(operator):
            raise HTTPException(status_code=403, detail="仅平台管理员可申请 break-glass")
        tenant = await self.db.get(Tenant, tenant_id)
        if tenant is None:
            raise HTTPException(status_code=404, detail="租户不存在")
        text = (reason or "").strip()
        if len(text) < 4:
            raise HTTPException(status_code=422, detail="break-glass 申请必须填写原因")
        if scope_type not in ("tenant", "database", "workspace"):
            raise HTTPException(status_code=422, detail="不支持的 break-glass 范围")
        minutes = max(5, min(int(duration_minutes or 60), 240))
        if scope_type == "tenant":
            scope_id = None
        elif scope_type == "database":
            raw_scope = (scope_id or "").strip()
            if not raw_scope:
                raise HTTPException(status_code=422, detail="该范围必须指定 scope_id")
            try:
                db_id = int(raw_scope)
            except (TypeError, ValueError) as exc:
                raise HTTPException(status_code=422, detail="知识库范围 scope_id 必须是知识库 ID") from exc
            database = await self.db.get(Database, db_id)
            if database is None:
                raise HTTPException(status_code=404, detail="知识库不存在")
            legacy_tenant = await self.db.get(Tenant, tenant_id)
            belongs = database.tenant_id == tenant_id or (
                legacy_tenant is not None and legacy_tenant.database_id == db_id
            )
            if not belongs:
                raise HTTPException(status_code=422, detail="知识库不属于该租户")
            scope_id = str(db_id)
        elif not (scope_id or "").strip():
            raise HTTPException(status_code=422, detail="该范围必须指定 scope_id")
        row = BreakGlassRequest(
            tenant_id=tenant_id,
            operator_user_id=operator.id,
            scope_type=scope_type,
            scope_id=(scope_id or None),
            reason=text[:1000],
            status="pending",
            meta={"requested_minutes": minutes},
        )
        self.db.add(row)
        await self.db.commit()
        await self.db.refresh(row)
        return row

    async def decide_break_glass(
        self,
        request_id: str | UUID,
        approver: User,
        *,
        approve: bool,
        note: str = "",
        ttl_minutes: int = 60,
    ) -> BreakGlassRequest:
        try:
            rid = request_id if isinstance(request_id, UUID) else UUID(str(request_id))
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=404, detail="申请不存在") from exc
        row = await self.db.get(BreakGlassRequest, rid)
        if row is None:
            raise HTTPException(status_code=404, detail="申请不存在")
        if row.status != "pending":
            raise HTTPException(status_code=409, detail=f"申请已处理：{row.status}")
        if not await self._is_tenant_admin(approver.id, row.tenant_id):
            # 平台管理员身份本身不构成对租户内容的审批权：只有该租户 owner/admin 可审批
            # （含申请人本人同时是该租户管理员的情形；已确认「不强制职责分离」，全程留痕）。
            raise HTTPException(status_code=403, detail="仅该租户所有者/管理员可审批 break-glass")
        now = _now()
        row.status = "approved" if approve else "denied"
        row.approved_by = approver.id
        row.approved_at = now
        row.decision_note = (note or "").strip()[:500]
        if approve:
            minutes = max(5, min(int(ttl_minutes or 60), 240))
            row.expires_at = now + timedelta(minutes=minutes)
            row.meta = {**(row.meta or {}), "granted_minutes": minutes}
            await self._touch_acl_epoch(row.tenant_id)
        await self.db.commit()
        await self.db.refresh(row)
        return row

    async def _is_tenant_admin(self, user_id: int, tenant_id: int) -> bool:
        row = await self.db.scalar(
            select(TenantMember.id).where(
                TenantMember.tenant_id == tenant_id,
                TenantMember.user_id == user_id,
                TenantMember.role.in_(("owner", "admin")),
            )
        )
        return row is not None

    async def _break_glass_scope(
        self, *, user_id: int, tenant_id: int, resource_type: str
    ) -> tuple[bool, set[str]]:
        """返回 (是否租户级不受限, 该资源类型的 scoped ID 集合)。"""
        now = _now()
        rows = (
            await self.db.execute(
                select(BreakGlassRequest).where(
                    BreakGlassRequest.operator_user_id == user_id,
                    BreakGlassRequest.tenant_id == tenant_id,
                    BreakGlassRequest.status == "approved",
                    BreakGlassRequest.expires_at.is_not(None),
                    BreakGlassRequest.expires_at > now,
                )
            )
        ).scalars().all()
        scoped: set[str] = set()
        for row in rows:
            if row.scope_type == "tenant":
                return True, set()
            if row.scope_type == resource_type:
                if not row.scope_id or row.scope_id == "*":
                    return True, set()
                scoped.add(str(row.scope_id))
        return False, scoped

    async def active_break_glass(
        self,
        *,
        user_id: int,
        tenant_id: int,
        resource_type: str | None = None,
        resource_id: str | None = None,
    ) -> bool:
        now = _now()
        rows = (
            await self.db.execute(
                select(BreakGlassRequest).where(
                    BreakGlassRequest.operator_user_id == user_id,
                    BreakGlassRequest.tenant_id == tenant_id,
                    BreakGlassRequest.status == "approved",
                    BreakGlassRequest.expires_at.is_not(None),
                    BreakGlassRequest.expires_at > now,
                )
            )
        ).scalars().all()
        for row in rows:
            if row.scope_type == "tenant":
                return True
            if (
                resource_type is not None
                and row.scope_type == resource_type
                and (not row.scope_id or row.scope_id == "*" or row.scope_id == str(resource_id))
            ):
                return True
        return False

    async def list_break_glass(
        self, *, user: User, tenant_id: int | None = None
    ) -> list[BreakGlassRequest]:
        stmt = select(BreakGlassRequest).order_by(BreakGlassRequest.created_at.desc())
        if tenant_id is not None and not is_admin(user):
            if not await self._is_tenant_admin(user.id, tenant_id):
                raise HTTPException(status_code=403, detail="无权查看该租户申请")
            stmt = stmt.where(BreakGlassRequest.tenant_id == tenant_id)
        elif not is_admin(user):
            raise HTTPException(status_code=403, detail="仅平台管理员或租户管理员可查看")
        if tenant_id is not None:
            stmt = stmt.where(BreakGlassRequest.tenant_id == tenant_id)
        if not is_admin(user):
            stmt = stmt.where(BreakGlassRequest.tenant_id == tenant_id)
        return list((await self.db.execute(stmt.limit(100))).scalars().all())
