# src/permissions/service.py
from datetime import datetime, timezone

from fastapi import Depends, HTTPException, status
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from src.authz_policy import (
    CAP_KB_MANAGE_ALL,
    CAP_KB_READ_ALL,
    CAP_KB_WRITE_ALL,
    DEFAULT_CLEARANCE,
    TenantActor,
    classification_rank,
    load_tenant_actor,
    max_classification,
    normalize_classification,
    policy_engine,
)
from src.client import get_relation_db
from src.user.auth.service import is_admin as is_admin_
from src.models import (
    BreakGlassRequest,
    User,
    Tenant,
    TenantMember,
    Database,
    Collection,
    Document,
    DocumentChunk,
    UserDatabasePermission,
)


async def _active_break_glass_database_ids(
    relation_db: AsyncSession, user_id: int
) -> set[int]:
    now = datetime.now(timezone.utc)
    rows = (
        await relation_db.execute(
            select(BreakGlassRequest).where(
                BreakGlassRequest.operator_user_id == user_id,
                BreakGlassRequest.status == "approved",
                BreakGlassRequest.expires_at.is_not(None),
                BreakGlassRequest.expires_at > now,
            )
        )
    ).scalars().all()
    ids: set[int] = set()
    for row in rows:
        if row.scope_type == "tenant":
            # 多知识库归属 Database.tenant_id + 旧单库绑定 Tenant.database_id
            bound = (
                await relation_db.execute(
                    select(Database.id).where(Database.tenant_id == row.tenant_id)
                )
            ).scalars().all()
            ids.update(int(db_id) for db_id in bound)
            legacy = (
                await relation_db.execute(
                    select(Tenant.database_id).where(
                        Tenant.id == row.tenant_id, Tenant.database_id.is_not(None)
                    )
                )
            ).scalar_one_or_none()
            if legacy is not None:
                ids.add(int(legacy))
        elif row.scope_type == "database" and row.scope_id:
            try:
                ids.add(int(row.scope_id))
            except (TypeError, ValueError):
                continue
    return ids


async def accessible_database_ids(relation_db: AsyncSession, user_id: int):
    """这个用户能读哪些知识库；返回集合（不再是 admin → None 全放行）。

    口径：直接授权（can_read）+ 活动租户成员绑定库 + 有效 break-glass（限时/审计）
    + 管理员对未绑定租户的遗留库的兼容可见；
    租户绑定的知识库不再因全局管理员身份自动可见。
    """
    user_result = await relation_db.execute(select(User).where(User.id == user_id))
    user = user_result.scalar_one_or_none()
    if user is None:
        return set()

    perm_result = await relation_db.execute(
        select(UserDatabasePermission.database_id).where(
            UserDatabasePermission.user_id == user_id,
            UserDatabasePermission.can_read == True,  # noqa: E712
        )
    )
    ids = {int(row[0]) for row in perm_result.all()}

    member_ids = {
        int(row[0])
        for row in (
            await relation_db.execute(
                select(TenantMember.tenant_id).where(TenantMember.user_id == user_id)
            )
        ).all()
    }
    if member_ids:
        # 只按当前活动租户（会话 tid / 上下文）聚合该租户名下库。
        # 其它成员租户需切换活动租户；显式 break-glass 与直接授权仍在下方追加。
        active_tid = int(user.tenant_id) if user.tenant_id is not None else None
        if active_tid is not None and active_tid in member_ids:
            direct_bound = await relation_db.execute(
                select(Database.id).where(Database.tenant_id == active_tid)
            )
            ids.update(int(row[0]) for row in direct_bound.all())
            bound_result = await relation_db.execute(
                select(Tenant.database_id).where(
                    Tenant.id == active_tid, Tenant.database_id.is_not(None)
                )
            )
            ids.update(int(row[0]) for row in bound_result.all())
            from src.share.service import trusted_shared_database_ids  # noqa: PLC0415

            ids.update(await trusted_shared_database_ids(relation_db, active_tid))
    ids.update(await _active_break_glass_database_ids(relation_db, user_id))

    # 兼容迁移期：没有归属任何租户的遗留知识库仍由管理员维护；绑定租户的库需成员/授权/break-glass。
    if is_admin_(user):
        bound_subq = select(Tenant.database_id).where(Tenant.database_id.is_not(None))
        unbound = (
            await relation_db.execute(
                select(Database.id).where(
                    Database.tenant_id.is_(None),
                    Database.id.not_in(bound_subq),
                )
            )
        ).scalars().all()
        ids.update(int(item) for item in unbound)
    if not ids:
        return set()
    # 密级/clearance 强制条件：超过成员许可的库（含直接授权、共享、break-glass）不可见。
    rows = (
        await relation_db.execute(
            select(
                Database.id,
                Database.classification,
                func.coalesce(Database.tenant_id, Tenant.id),
            )
            .outerjoin(Tenant, Tenant.database_id == Database.id)
            .where(Database.id.in_(ids))
        )
    ).all()
    allowed: set[int] = set()
    perm = PermissionService(relation_db)
    for db_id, classification, tenant_id in rows:
        if tenant_id is None:
            # 未绑定租户的遗留库仅管理员兼容维护，不套用租户 clearance。
            allowed.add(int(db_id))
            continue
        if await perm._clearance_allows(
            user_id,
            int(tenant_id),
            classification,
            db_id=int(db_id),
            permission="read",
        ):
            allowed.add(int(db_id))
    return allowed


class PermissionService:
    def __init__(self, relation_db: AsyncSession):
        self.relation_db = relation_db
        self._actor_cache: dict[tuple[int, int], TenantActor | None] = {}

    async def _actor(
        self, user_id: int, tenant_id: int | None
    ) -> TenantActor | None:
        if tenant_id is None:
            return None
        key = (int(user_id), int(tenant_id))
        if key not in self._actor_cache:
            self._actor_cache[key] = await load_tenant_actor(
                self.relation_db, user_id, int(tenant_id)
            )
        return self._actor_cache[key]

    async def _clearance(self, user_id: int, tenant_id: int | None) -> str:
        actor = await self._actor(user_id, tenant_id)
        return actor.clearance if actor is not None else DEFAULT_CLEARANCE

    async def _has_capability(
        self, user_id: int, tenant_id: int | None, capability: str
    ) -> bool:
        actor = await self._actor(user_id, tenant_id)
        return actor is not None and capability in actor.capabilities

    async def has_tenant_capability(
        self, user_id: int, tenant_id: int, capability: str
    ) -> bool:
        return await self._has_capability(user_id, tenant_id, capability)

    async def _has_active_capability(
        self, user_id: int, tenant_id: int, capability: str
    ) -> bool:
        active = await self._active_tenant_id(user_id)
        if active is None or int(active) != int(tenant_id):
            return False
        return await self._has_capability(user_id, tenant_id, capability)

    async def _clearance_for_access(
        self,
        user_id: int,
        tenant_id: int,
        *,
        db_id: int | None = None,
        permission: str = "read",
    ) -> str:
        """取得访问者在这个资源访问路径上的有效 clearance。

        - 资源租户成员：用该租户成员许可（审核/租户管理员不能绕过）；
        - 非成员经显式库授权或有效可信共享合同访问：用其活动租户的成员许可；
        - 其余（平台管理员 break-glass、遗留直连）：最低默认 internal。
        """
        actor = await self._actor(user_id, int(tenant_id))
        if actor is not None:
            return actor.clearance
        active = await self._active_tenant_id(user_id)
        if active is None or int(active) == int(tenant_id) or db_id is None:
            return DEFAULT_CLEARANCE
        direct = await self.relation_db.scalar(
            select(UserDatabasePermission.id).where(
                UserDatabasePermission.user_id == user_id,
                UserDatabasePermission.database_id == int(db_id),
            )
        )
        via_share = False
        if direct is None:
            from src.share.service import trusted_database_permission  # noqa: PLC0415

            via_share = await trusted_database_permission(
                self.relation_db,
                user_id=user_id,
                database_id=int(db_id),
                owner_tenant_id=int(tenant_id),
                permission="read",
            )
        if direct is None and not via_share:
            return DEFAULT_CLEARANCE
        other = await self._actor(user_id, int(active))
        return other.clearance if other is not None else DEFAULT_CLEARANCE

    async def _clearance_allows(
        self,
        user_id: int,
        tenant_id: int | None,
        classification: str | None,
        *,
        db_id: int | None = None,
        permission: str = "read",
    ) -> bool:
        if tenant_id is None:
            return True
        clearance = await self._clearance_for_access(
            user_id,
            int(tenant_id),
            db_id=db_id,
            permission=permission,
        )
        return policy_engine.clearance_allows(clearance, classification)

    async def require_read_database(self, user_id: int, database_name: str):
        if not await self.can_read_database(user_id, database_name):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"您无权访问知识库 {database_name}",
            )

    async def require_write_database(self, user_id: int, database_name: str):
        if not await self.can_write_database(user_id, database_name):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"您无权写入知识库 {database_name}",
            )

    async def require_admin(self, user_id: int):
        if not await self.is_admin(user_id):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="仅管理员可执行此操作",
            )

    async def get_user_database_permissions(self, user_id: int):
        # 原来每条授权再查一次 Database —— 面板里一个用户几十条授权就是几十次往返。
        result = await self.relation_db.execute(
            select(UserDatabasePermission, Database.name)
            .outerjoin(Database, Database.id == UserDatabasePermission.database_id)
            .where(UserDatabasePermission.user_id == user_id)
            .order_by(Database.name)
        )
        return [
            {
                "id": p.id,
                "database_id": p.database_id,
                "database_name": db_name,
                "can_read": p.can_read,
                "can_write": p.can_write,
                "can_manage": p.can_manage,
            }
            for p, db_name in result.all()
        ]

    # ═══ 角色判断 ═══
    async def is_admin(self, user_id: int) -> bool:
        result = await self.relation_db.execute(select(User).where(User.id == user_id))
        return is_admin_(result.scalar_one_or_none())

    async def is_tenant_owner(self, user_id: int, tenant_id: int) -> bool:
        result = await self.relation_db.execute(
            select(TenantMember.id).where(
                TenantMember.user_id == user_id,
                TenantMember.tenant_id == tenant_id,
                TenantMember.role == "owner",
            )
        )
        return result.scalar_one_or_none() is not None

    async def is_tenant_admin(self, user_id: int, tenant_id: int) -> bool:
        result = await self.relation_db.execute(
            select(TenantMember.id).where(
                TenantMember.user_id == user_id,
                TenantMember.tenant_id == tenant_id,
                TenantMember.role.in_(("owner", "admin")),
            )
        )
        return result.scalar_one_or_none() is not None

    async def is_tenant_member(self, user_id: int, tenant_id: int) -> bool:
        """成员事实（租户成员表）；用于成员管理/授权对象校验。

        数据面访问请用 `is_active_tenant_member`：活动租户不匹配不能读该租户资源。
        """
        result = await self.relation_db.execute(
            select(TenantMember).where(
                TenantMember.user_id == user_id,
                TenantMember.tenant_id == tenant_id,
            )
        )
        return result.scalar_one_or_none() is not None

    async def _active_tenant_id(self, user_id: int) -> int | None:
        user = await self.relation_db.get(User, user_id)
        if user is None or user.tenant_id is None:
            return None
        return int(user.tenant_id)

    async def is_active_tenant_member(self, user_id: int, tenant_id: int) -> bool:
        """活动租户上下文下是否是目标租户成员（只认 tenant_member 成员事实）。"""
        active = await self._active_tenant_id(user_id)
        if active is None or int(tenant_id) != active:
            return False
        return await self.is_tenant_member(user_id, tenant_id)

    async def is_active_tenant_admin(self, user_id: int, tenant_id: int) -> bool:
        active = await self._active_tenant_id(user_id)
        if active is None or int(tenant_id) != active:
            return False
        return await self.is_tenant_admin(user_id, tenant_id)

    # ═══ 定位 ═══
    async def _locate_database(self, database_name: str):
        """按名字一次取回 (database_id, tenant_id, classification)。"""
        result = await self.relation_db.execute(
            select(
                Database.id,
                func.coalesce(Database.tenant_id, Tenant.id),
                Database.classification,
            )
            .outerjoin(Tenant, Tenant.database_id == Database.id)
            .where(Database.name == database_name)
        )
        return result.first()

    async def _authz_check(
        self, user_id: int, tenant_id: int, db_id: int, permission: str
    ) -> bool:
        from .authz import AuthzService  # noqa: PLC0415

        return await AuthzService(self.relation_db).check(
            user_id=user_id,
            tenant_id=tenant_id,
            resource_type="database",
            resource_id=str(db_id),
            permission=permission,
        )

    # ═══ 数据库权限 ═══
    async def can_read_database(self, user_id: int, database_name: str) -> bool:
        located = await self._locate_database(database_name)
        if not located:
            return False
        db_id, tenant_id, classification = located
        if tenant_id is not None and not await self._clearance_allows(
            user_id,
            int(tenant_id),
            classification,
            db_id=int(db_id),
            permission="read",
        ):
            return False

        # 1. 直接授权检查
        perm_result = await self.relation_db.execute(
            select(UserDatabasePermission).where(
                UserDatabasePermission.user_id == user_id,
                UserDatabasePermission.database_id == db_id,
                UserDatabasePermission.can_read == True,  # noqa: E712
            )
        )
        if perm_result.scalar_one_or_none():
            return True

        # 2. 通过租户间接授权
        if tenant_id:
            if await self.is_active_tenant_member(user_id, tenant_id):
                return True
            from src.share.service import trusted_database_permission  # noqa: PLC0415

            if await trusted_database_permission(
                self.relation_db,
                user_id=user_id,
                database_id=int(db_id),
                owner_tenant_id=int(tenant_id),
                permission="read",
            ):
                return True
            # 非活动成员/非成员（如平台管理员）只能靠 break-glass 或显式 relation 读取
            return await self._authz_check(user_id, int(tenant_id), int(db_id), "read")

        # 3. 未绑定租户的遗留库：管理员仍可维护（迁移期兼容）
        return await self.is_admin(user_id)

    async def can_write_database(self, user_id: int, database_name: str) -> bool:
        located = await self._locate_database(database_name)
        if not located:
            return False
        db_id, tenant_id, classification = located
        if tenant_id is not None and not await self._clearance_allows(
            user_id,
            int(tenant_id),
            classification,
            db_id=int(db_id),
            permission="write",
        ):
            return False

        # 直接授权
        perm_result = await self.relation_db.execute(
            select(UserDatabasePermission).where(
                UserDatabasePermission.user_id == user_id,
                UserDatabasePermission.database_id == db_id,
                UserDatabasePermission.can_write == True,  # noqa: E712
            )
        )
        if perm_result.scalar_one_or_none():
            return True

        if tenant_id:
            # 具备 kb.write_all 的角色（owner/admin/自定义能力）可写；其余由 relation 决定
            if await self._has_active_capability(
                user_id, int(tenant_id), CAP_KB_WRITE_ALL
            ):
                return True
            from src.share.service import trusted_database_permission  # noqa: PLC0415

            if await trusted_database_permission(
                self.relation_db,
                user_id=user_id,
                database_id=int(db_id),
                owner_tenant_id=int(tenant_id),
                permission="write",
            ):
                return True
            return await self._authz_check(user_id, int(tenant_id), int(db_id), "write")

        # 未绑定租户的遗留库：管理员仍可维护
        return await self.is_admin(user_id)

    async def can_manage_database(self, user_id: int, database_name: str) -> bool:
        """数据库权限管理：具备 kb.manage_all、持 can_manage 直授、或 relation manage；
        未绑定租户的遗留库由管理员管理。平台管理员对租户绑定库没有默认旁路。"""
        located = await self._locate_database(database_name)
        if not located:
            return False
        db_id, tenant_id, classification = located
        if tenant_id is not None and not await self._clearance_allows(
            user_id,
            int(tenant_id),
            classification,
            db_id=int(db_id),
            permission="manage",
        ):
            return False
        if tenant_id and await self._has_active_capability(
            user_id, int(tenant_id), CAP_KB_MANAGE_ALL
        ):
            return True
        result = await self.relation_db.execute(
            select(UserDatabasePermission.id).where(
                UserDatabasePermission.user_id == user_id,
                UserDatabasePermission.database_id == db_id,
                UserDatabasePermission.can_manage == True,  # noqa: E712
            )
        )
        if result.scalar_one_or_none() is not None:
            return True
        if tenant_id:
            return await self._authz_check(user_id, int(tenant_id), int(db_id), "manage")
        return await self.is_admin(user_id)

    async def require_manage_database_by_id(self, user_id: int, database_id: int):
        database = await self.relation_db.get(Database, database_id)
        if database is None:
            raise HTTPException(status_code=404, detail="知识库不存在")
        if not await self.can_manage_database(user_id, database.name):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"您无权管理知识库 {database.name} 的授权",
            )

    async def require_manage_database(self, user_id: int, database_name: str):
        if not await self.can_manage_database(user_id, database_name):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"您无权管理知识库 {database_name} 的授权",
            )

    # ═══ 知识库资源层级权限（KB → Collection → Document → Chunk） ═══
    @staticmethod
    def chunk_resource_id(doc_id, chunk_id: int) -> str:
        return f"{doc_id}:{chunk_id}"

    @staticmethod
    def _permission_of(require_write: bool, permission: str | None) -> str:
        perm = permission or ("write" if require_write else "read")
        if perm not in ("read", "write", "manage", "owner"):
            raise HTTPException(status_code=422, detail=f"未知权限：{perm}")
        return perm

    async def _database_allowed(self, user_id: int, database_name: str, permission: str) -> bool:
        if permission == "read":
            return await self.can_read_database(user_id, database_name)
        if permission == "write":
            return await self.can_write_database(user_id, database_name)
        return await self.can_manage_database(user_id, database_name)

    async def _resource_allowed(
        self,
        user_id: int,
        *,
        permission: str,
        tenant_id: int | None,
        db_id: int | None,
        db_name: str,
        resource_type: str,
        resource_id: str,
        inherit_acl: bool,
        parent_allowed,
        classification: str | None = None,
    ) -> bool:
        if tenant_id is not None:
            if not await self._clearance_allows(
                user_id,
                int(tenant_id),
                classification,
                db_id=db_id,
                permission=permission,
            ):
                return False
            cap = (
                CAP_KB_MANAGE_ALL
                if permission in ("manage", "owner")
                else CAP_KB_WRITE_ALL
                if permission == "write"
                else CAP_KB_READ_ALL
            )
            if await self._has_active_capability(user_id, int(tenant_id), cap):
                return True
            from .authz import AuthzService  # noqa: PLC0415

            svc = AuthzService(self.relation_db)
            # 记忆/内容读取：具备有效 break-glass 可跨租户读（仅 read）
            if permission == "read" and await svc.active_break_glass(
                user_id=user_id,
                tenant_id=tenant_id,
                resource_type="database",
                resource_id=str(db_id),
            ):
                return True
            if await svc.check(
                user_id=user_id,
                tenant_id=tenant_id,
                resource_type=resource_type,
                resource_id=resource_id,
                permission=permission,
            ):
                return True
        elif await self.is_admin(user_id):
            # 未绑定租户的遗留库/集合迁移期兼容
            return True

        if not inherit_acl:
            # 独立权限：只认自身显式 relation（已检查）、租户管理员（已检查）、break-glass（已检查）
            return False
        return bool(await parent_allowed(permission))

    async def _collection_info_by_name(self, name: str):
        result = await self.relation_db.execute(
            select(
                Collection.id,
                Collection.name,
                Collection.inherit_acl,
                Collection.database_id,
                Database.name,
                Database.id,
                func.coalesce(Database.tenant_id, Tenant.id),
                Database.classification,
                Collection.classification,
            )
            .join(Database, Database.id == Collection.database_id)
            .outerjoin(Tenant, Tenant.database_id == Database.id)
            .where(Collection.name == name)
        )
        row = result.first()
        if not row:
            return None
        (
            cid, cname, inherit, dbid, dbname, db_pk, tenant_id,
            db_class, col_class,
        ) = row
        return {
            "collection_id": int(cid),
            "collection_name": cname,
            "inherit_acl": bool(inherit),
            "database_id": int(dbid),
            "database_name": dbname,
            "db_pk": int(db_pk) if db_pk is not None else None,
            "tenant_id": int(tenant_id) if tenant_id is not None else None,
            "database_classification": db_class,
            "classification": max_classification(db_class, col_class),
            "own_classification": col_class,
        }

    async def _collection_info_by_id(self, collection_id: int):
        result = await self.relation_db.execute(
            select(
                Collection.id,
                Collection.name,
                Collection.inherit_acl,
                Collection.database_id,
                Database.name,
                Database.id,
                func.coalesce(Database.tenant_id, Tenant.id),
                Database.classification,
                Collection.classification,
            )
            .join(Database, Database.id == Collection.database_id)
            .outerjoin(Tenant, Tenant.database_id == Database.id)
            .where(Collection.id == collection_id)
        )
        row = result.first()
        if not row:
            return None
        (
            cid, cname, inherit, dbid, dbname, db_pk, tenant_id,
            db_class, col_class,
        ) = row
        return {
            "collection_id": int(cid),
            "collection_name": cname,
            "inherit_acl": bool(inherit),
            "database_id": int(dbid),
            "database_name": dbname,
            "db_pk": int(db_pk) if db_pk is not None else None,
            "tenant_id": int(tenant_id) if tenant_id is not None else None,
            "database_classification": db_class,
            "classification": max_classification(db_class, col_class),
            "own_classification": col_class,
        }

    async def _document_info(self, document_id):
        from uuid import UUID  # noqa: PLC0415

        try:
            uid = document_id if isinstance(document_id, UUID) else UUID(str(document_id))
        except (TypeError, ValueError):
            return None
        result = await self.relation_db.execute(
            select(
                Document.id,
                Document.inherit_acl,
                Collection.id,
                Collection.name,
                Collection.inherit_acl,
                Collection.database_id,
                Database.name,
                Database.id,
                func.coalesce(Database.tenant_id, Tenant.id),
                Document.classification,
                Database.classification,
                Collection.classification,
            )
            .join(Collection, Collection.id == Document.collection_id)
            .join(Database, Database.id == Collection.database_id)
            .outerjoin(Tenant, Tenant.database_id == Database.id)
            .where(Document.id == uid)
        )
        row = result.first()
        if not row:
            return None
        (
            doc_id, doc_inherit, cid, cname, c_inherit, dbid, dbname, db_pk,
            tenant_id, doc_class, db_class, col_class,
        ) = row
        col_effective = max_classification(db_class, col_class)
        doc_effective = max_classification(col_effective, doc_class)
        return {
            "document_id": str(doc_id),
            "inherit_acl": bool(doc_inherit),
            "classification": doc_effective,
            "own_classification": doc_class,
            "collection": {
                "collection_id": int(cid),
                "collection_name": cname,
                "inherit_acl": bool(c_inherit),
                "database_id": int(dbid),
                "database_name": dbname,
                "db_pk": int(db_pk) if db_pk is not None else None,
                "tenant_id": int(tenant_id) if tenant_id is not None else None,
                "database_classification": db_class,
                "classification": col_effective,
                "own_classification": col_class,
            },
        }

    async def _chunk_info(self, doc_id, chunk_id: int):
        from uuid import UUID  # noqa: PLC0415

        try:
            uid = doc_id if isinstance(doc_id, UUID) else UUID(str(doc_id))
        except (TypeError, ValueError):
            return None
        doc_info = await self._document_info(uid)
        if doc_info is None:
            return None
        row = (
            await self.relation_db.execute(
                select(DocumentChunk.inherit_acl).where(
                    DocumentChunk.doc_id == uid,
                    DocumentChunk.id == chunk_id,
                )
            )
        ).first()
        if row is None:
            return None
        return {
            "inherit_acl": bool(row[0]),
            "document": doc_info,
            "resource_id": self.chunk_resource_id(str(uid), chunk_id),
        }

    async def _collection_allowed_info(self, user_id: int, info: dict, permission: str) -> bool:
        async def parent(perm: str) -> bool:
            return await self._database_allowed(user_id, info["database_name"], perm)

        return await self._resource_allowed(
            user_id,
            permission=permission,
            tenant_id=info["tenant_id"],
            db_id=info["db_pk"],
            db_name=info["database_name"],
            resource_type="collection",
            resource_id=str(info["collection_id"]),
            inherit_acl=info["inherit_acl"],
            parent_allowed=parent,
            classification=info["classification"],
        )

    async def _document_allowed_info(self, user_id: int, info: dict, permission: str) -> bool:
        col = info["collection"]

        async def parent(perm: str) -> bool:
            return await self._collection_allowed_info(user_id, col, perm)

        return await self._resource_allowed(
            user_id,
            permission=permission,
            tenant_id=col["tenant_id"],
            db_id=col["db_pk"],
            db_name=col["database_name"],
            resource_type="document",
            resource_id=info["document_id"],
            inherit_acl=info["inherit_acl"],
            parent_allowed=parent,
            classification=info["classification"],
        )

    async def can_access_collection(
        self,
        user_id: int,
        collection_name: str,
        require_write: bool = False,
        *,
        permission: str | None = None,
    ) -> bool:
        info = await self._collection_info_by_name(collection_name)
        if info is None:
            return False
        perm = self._permission_of(require_write, permission)
        return await self._collection_allowed_info(user_id, info, perm)

    async def can_access_collection_by_id(
        self,
        user_id: int,
        collection_id: int,
        require_write: bool = False,
        *,
        permission: str | None = None,
    ) -> bool:
        info = await self._collection_info_by_id(collection_id)
        if info is None:
            return False
        perm = self._permission_of(require_write, permission)
        return await self._collection_allowed_info(user_id, info, perm)

    async def can_access_document(
        self,
        user_id: int,
        document_id: str,
        require_write: bool = False,
        *,
        permission: str | None = None,
    ) -> bool:
        info = await self._document_info(document_id)
        if info is None:
            return False
        perm = self._permission_of(require_write, permission)
        return await self._document_allowed_info(user_id, info, perm)

    async def can_access_chunk(
        self,
        user_id: int,
        doc_id,
        chunk_id: int,
        require_write: bool = False,
        *,
        permission: str | None = None,
    ) -> bool:
        info = await self._chunk_info(doc_id, chunk_id)
        if info is None:
            return False
        perm = self._permission_of(require_write, permission)
        doc_info = info["document"]
        col = doc_info["collection"]

        async def parent(next_perm: str) -> bool:
            return await self._document_allowed_info(user_id, doc_info, next_perm)

        return await self._resource_allowed(
            user_id,
            permission=perm,
            tenant_id=col["tenant_id"],
            db_id=col["db_pk"],
            db_name=col["database_name"],
            resource_type="chunk",
            resource_id=info["resource_id"],
            inherit_acl=info["inherit_acl"],
            parent_allowed=parent,
            classification=doc_info["classification"],
        )

    async def can_access_source(
        self,
        user_id: int,
        database_name: str,
        collection_name: str,
        require_write: bool = False,
        *,
        permission: str | None = None,
    ) -> bool:
        """集合来源 (database_name, collection_name) 的严格校验：拒绝跨库同名冒充。"""
        info = await self._collection_info_by_name(collection_name)
        if info is None or info["database_name"] != database_name:
            return False
        perm = self._permission_of(require_write, permission)
        return await self._collection_allowed_info(user_id, info, perm)

    async def require_read_source(
        self, user_id: int, database_name: str, collection_name: str
    ):
        if not await self.can_access_source(
            user_id, database_name, collection_name, permission="read"
        ):
            raise HTTPException(
                status_code=403,
                detail=f"您无权访问知识库集合 {database_name}/{collection_name}",
            )

    async def require_write_source(
        self, user_id: int, database_name: str, collection_name: str
    ):
        if not await self.can_access_source(
            user_id, database_name, collection_name, require_write=True
        ):
            raise HTTPException(
                status_code=403,
                detail=f"您无权写入知识库集合 {database_name}/{collection_name}",
            )

    async def allowed_document_ids_for_source(
        self, user_id: int, database_name: str, collection_name: str
    ) -> list[str] | None:
        """向量检索前的文档级 ACL + 密级下推：返回可见 doc_id；None = 无需文档过滤。

        独立文档（inherit_acl=False）不进向量召回候选，避免 HNSW 名额被权限外文档占掉；
        分块级独立 ACL 仍由 filter_chunk_hits 在送模型前复核。
        """
        info = await self._collection_info_by_name(collection_name)
        if info is None or info["database_name"] != database_name:
            return []
        if not await self._collection_allowed_info(user_id, info, "read"):
            return []
        rows = (
            await self.relation_db.execute(
                select(
                    Document.id,
                    Document.inherit_acl,
                    Document.classification,
                ).where(Document.collection_id == info["collection_id"])
            )
        ).all()
        if not rows:
            return []
        tenant_id = info["tenant_id"]
        if tenant_id is None:
            return None if await self.is_admin(user_id) else []
        from .authz import AuthzService  # noqa: PLC0415

        svc = AuthzService(self.relation_db)
        tid = int(tenant_id)
        if await self._has_active_capability(
            user_id, tid, CAP_KB_READ_ALL
        ) or await svc.active_break_glass(
            user_id=user_id,
            tenant_id=tid,
            resource_type="database",
            resource_id=str(info["db_pk"]),
        ):
            acl_allowed = {str(doc_id) for doc_id, _inherit, _cls in rows}
        elif all(bool(inherit) for _doc_id, inherit, _cls in rows):
            acl_allowed = {str(doc_id) for doc_id, _inherit, _cls in rows}
        else:
            visible_docs = await svc.visible_resource_ids(
                user_id=user_id,
                tenant_id=tid,
                resource_type="document",
                permission="read",
            )
            if visible_docs is None:
                acl_allowed = {str(doc_id) for doc_id, _inherit, _cls in rows}
            else:
                acl_allowed = {
                    str(doc_id)
                    for doc_id, inherit, _cls in rows
                    if bool(inherit) or str(doc_id) in visible_docs
                }
        clearance = await self._clearance_for_access(
            user_id, tid, db_id=info["db_pk"], permission="read"
        )
        parent_class = info["classification"]
        allowed = sorted(
            {
                str(doc_id)
                for doc_id, _inherit, doc_class in rows
                if str(doc_id) in acl_allowed
                and policy_engine.clearance_allows(
                    clearance, max_classification(parent_class, doc_class)
                )
            }
        )
        if len(allowed) == len(rows):
            return None
        return allowed

    async def chunk_filter_for_source(
        self, user_id: int, database_name: str, collection_name: str
    ) -> str | None:
        """向量检索前的文档+分块级 ACL 与密级下推表达式；None=不过滤，""=无结果。

        复用 Milvus 既有标量字段 doc_id/chunk_id（无需重建集合 schema）：
        - 文档级独立/不可见/超 clearance 文档不进入 doc_id 列表；
        - 可读文档内 inherit_acl=False 的分块若没有显式分块授权，用 chunk_id not in 排除；
        - 显式授权的分块即使所属文档 ACL 不可读，也用 chunk_id in 额外放行（仍需密级通过）。
        """
        info = await self._collection_info_by_name(collection_name)
        if info is None or info["database_name"] != database_name:
            return ""
        if not await self._collection_allowed_info(user_id, info, "read"):
            return ""
        rows = (
            await self.relation_db.execute(
                select(
                    Document.id,
                    Document.inherit_acl,
                    Document.classification,
                ).where(Document.collection_id == info["collection_id"])
            )
        ).all()
        if not rows:
            return ""
        tenant_id = info["tenant_id"]
        if tenant_id is None:
            return None if await self.is_admin(user_id) else ""
        from src.vector.documents.acl import chunk_filter_expr  # noqa: PLC0415
        from .authz import AuthzService  # noqa: PLC0415

        svc = AuthzService(self.relation_db)
        tid = int(tenant_id)
        clearance = await self._clearance_for_access(
            user_id, tid, db_id=info["db_pk"], permission="read"
        )
        parent_class = info["classification"]
        clearance_ok_docs = {
            str(doc_id)
            for doc_id, _inherit, doc_class in rows
            if policy_engine.clearance_allows(
                clearance, max_classification(parent_class, doc_class)
            )
        }
        acl_unrestricted = await self._has_active_capability(
            user_id, tid, CAP_KB_READ_ALL
        ) or await svc.active_break_glass(
            user_id=user_id,
            tenant_id=tid,
            resource_type="database",
            resource_id=str(info["db_pk"]),
        )
        if acl_unrestricted:
            acl_allowed_docs = {str(doc_id) for doc_id, _inherit, _cls in rows}
        elif all(bool(inherit) for _doc_id, inherit, _cls in rows):
            acl_allowed_docs = {str(doc_id) for doc_id, _inherit, _cls in rows}
        else:
            visible_docs = await svc.visible_resource_ids(
                user_id=user_id,
                tenant_id=tid,
                resource_type="document",
                permission="read",
            )
            if visible_docs is None:
                acl_allowed_docs = {str(doc_id) for doc_id, _inherit, _cls in rows}
            else:
                acl_allowed_docs = {
                    str(doc_id)
                    for doc_id, inherit, _cls in rows
                    if bool(inherit) or str(doc_id) in visible_docs
                }
        allowed_docs = acl_allowed_docs & clearance_ok_docs
        doc_arg: list[str] | None
        if len(allowed_docs) == len(rows):
            doc_arg = None
        else:
            doc_arg = sorted(allowed_docs)

        independent_rows = (
            await self.relation_db.execute(
                select(DocumentChunk.id, DocumentChunk.doc_id)
                .join(Document, Document.id == DocumentChunk.doc_id)
                .where(
                    Document.collection_id == info["collection_id"],
                    DocumentChunk.inherit_acl.is_(False),
                )
            )
        ).all()
        visible_chunks = (
            None
            if acl_unrestricted
            else await svc.visible_resource_ids(
                user_id=user_id,
                tenant_id=tid,
                resource_type="chunk",
                permission="read",
            )
        )
        denied: list[int] = []
        extra: list[int] = []
        if visible_chunks is not None:
            visible_keys = {str(item) for item in visible_chunks}
            for chunk_id, doc_id in independent_rows:
                if str(doc_id) not in clearance_ok_docs:
                    continue
                key = self.chunk_resource_id(str(doc_id), int(chunk_id))
                if key not in visible_keys:
                    denied.append(int(chunk_id))
            if doc_arg is not None and visible_keys:
                candidate_ids: set[int] = set()
                for key in visible_keys:
                    try:
                        candidate_ids.add(int(key.rsplit(":", 1)[1]))
                    except (IndexError, ValueError):
                        continue
                if candidate_ids:
                    matched = (
                        await self.relation_db.execute(
                            select(DocumentChunk.id, DocumentChunk.doc_id)
                            .join(Document, Document.id == DocumentChunk.doc_id)
                            .where(
                                Document.collection_id == info["collection_id"],
                                DocumentChunk.id.in_(candidate_ids),
                            )
                        )
                    ).all()
                    for chunk_id, doc_id in matched:
                        dkey = str(doc_id)
                        key = self.chunk_resource_id(dkey, int(chunk_id))
                        if (
                            key in visible_keys
                            and dkey in clearance_ok_docs
                            and dkey not in allowed_docs
                        ):
                            extra.append(int(chunk_id))
        if doc_arg is None and not denied and not extra:
            return None
        if (
            doc_arg is not None
            and len(doc_arg) == len(rows)
            and not denied
            and not extra
        ):
            return None
        return chunk_filter_expr(
            doc_arg, denied_chunk_ids=denied, extra_chunk_ids=extra
        )

    async def filter_documents(self, user_id: int, documents: list) -> list:
        """文档列表的权限过滤：独立文档（inherit_acl=False）不在可读集合里随之暴露。"""
        out = []
        for document in documents or []:
            doc_id = getattr(document, "id", None)
            if doc_id is not None and await self.can_access_document(user_id, doc_id):
                out.append(document)
        return out

    async def filter_chunks(self, user_id: int, chunks: list) -> list:
        """分块列表的权限过滤：独立/受限分块不随文档可读而暴露。"""
        out = []
        for chunk in chunks or []:
            doc_id = getattr(chunk, "doc_id", None)
            chunk_id = getattr(chunk, "id", None)
            if (
                doc_id is not None
                and chunk_id is not None
                and await self.can_access_chunk(user_id, doc_id, chunk_id)
            ):
                out.append(chunk)
        return out

    async def filter_chunk_hits(
        self, user_id: int, hits: list[dict], *, nested_entity: bool = False
    ) -> list[dict]:
        """检索结果权限过滤：在补正文/重排/送模型之前逐块复核 ACL。"""
        out: list[dict] = []
        cache: dict[tuple[str, int], bool] = {}
        for hit in hits or []:
            src = (hit.get("entity") or {}) if nested_entity else hit
            raw_doc = src.get("doc_id")
            raw_chunk = src.get("chunk_id")
            if raw_doc is None or raw_chunk is None:
                continue
            try:
                doc_id = str(raw_doc)
                chunk_id = int(raw_chunk)
            except (TypeError, ValueError):
                continue
            key = (doc_id, chunk_id)
            allowed = cache.get(key)
            if allowed is None:
                allowed = await self.can_access_chunk(user_id, doc_id, chunk_id)
                cache[key] = allowed
            if allowed:
                out.append(hit)
        return out

    async def require_read_collection(self, user_id: int, collection_name: str):
        if not await self.can_access_collection(user_id, collection_name):
            raise HTTPException(status_code=403, detail=f"您无权访问集合 {collection_name}")

    async def require_write_collection(self, user_id: int, collection_name: str):
        if not await self.can_access_collection(user_id, collection_name, require_write=True):
            raise HTTPException(status_code=403, detail=f"您无权写入集合 {collection_name}")

    async def require_manage_collection(self, user_id: int, collection_name: str):
        if not await self.can_access_collection(
            user_id, collection_name, permission="manage"
        ):
            raise HTTPException(status_code=403, detail=f"您无权管理集合 {collection_name} 的权限")

    async def require_write_document(self, user_id: int, document_id: str):
        if not await self.can_access_document(user_id, document_id, require_write=True):
            raise HTTPException(status_code=403, detail="您无权写入该文档")

    async def require_manage_document(self, user_id: int, document_id: str):
        if not await self.can_access_document(user_id, document_id, permission="manage"):
            raise HTTPException(status_code=403, detail="您无权管理该文档的权限")

    async def require_write_chunk(self, user_id: int, doc_id, chunk_id: int):
        if not await self.can_access_chunk(user_id, doc_id, chunk_id, require_write=True):
            raise HTTPException(status_code=403, detail=f"您无权写入分块 {chunk_id}")

    async def require_manage_chunk(self, user_id: int, doc_id, chunk_id: int):
        if not await self.can_access_chunk(user_id, doc_id, chunk_id, permission="manage"):
            raise HTTPException(status_code=403, detail=f"您无权管理分块 {chunk_id} 的权限")

    async def accessible_collection_ids(self, user_id: int) -> set[int]:
        """当前用户可读的集合 id 集合：继承集合走库权限，独立集合走显式 relation/能力；
        同时套用路径最高密级 vs 成员 clearance（强制条件，管理员也不能绕过）。"""
        accessible_dbs = await accessible_database_ids(self.relation_db, user_id)
        user_row = await self.relation_db.get(User, user_id)
        active_tid = (
            int(user_row.tenant_id)
            if user_row is not None and user_row.tenant_id is not None
            else None
        )
        member_tenants: set[int] = set()
        if active_tid is not None and await self.is_tenant_member(user_id, active_tid):
            member_tenants.add(active_tid)
        tenant_db_ids: set[int] = set()
        if member_tenants:
            rows = await self.relation_db.execute(
                select(Database.id).where(Database.tenant_id.in_(member_tenants))
            )
            tenant_db_ids.update(int(r[0]) for r in rows.all())
            legacy = await self.relation_db.execute(
                select(Tenant.database_id).where(
                    Tenant.id.in_(member_tenants), Tenant.database_id.is_not(None)
                )
            )
            tenant_db_ids.update(int(r[0]) for r in legacy.all())
        target_db_ids = set(accessible_dbs) | tenant_db_ids
        if not target_db_ids:
            return set()
        db_rows = await self.relation_db.execute(
            select(
                Database.id,
                func.coalesce(Database.tenant_id, Tenant.id),
                Database.classification,
            )
            .outerjoin(Tenant, Tenant.database_id == Database.id)
            .where(Database.id.in_(target_db_ids))
        )
        db_tenant: dict[int, int | None] = {}
        db_classification: dict[int, str] = {}
        for db_id, tid, classification in db_rows.all():
            db_tenant[int(db_id)] = int(tid) if tid is not None else None
            db_classification[int(db_id)] = classification
        col_rows = await self.relation_db.execute(
            select(
                Collection.id,
                Collection.database_id,
                Collection.inherit_acl,
                Collection.classification,
            ).where(Collection.database_id.in_(target_db_ids))
        )
        columns = col_rows.all()
        from .authz import AuthzService  # noqa: PLC0415

        svc = AuthzService(self.relation_db)
        # 库级/租户级 break-glass：库里全部集合（含独立集合）都只读可见（密级仍强制）。
        break_glass_collections: set[int] = set()
        if columns:
            for dbid in {int(row[1]) for row in columns}:
                if await svc.active_break_glass(
                    user_id=user_id,
                    tenant_id=db_tenant.get(dbid) or -1,
                    resource_type="database",
                    resource_id=str(dbid),
                ):
                    break_glass_collections.add(dbid)
        all_tenants = set(member_tenants) | {
            tid for tid in db_tenant.values() if tid is not None
        }
        admin_tenants: set[int] = set()
        granted: dict[int, set[str]] = {}
        unrestricted: set[int] = set()
        for tid in all_tenants:
            if await self._has_active_capability(user_id, tid, CAP_KB_READ_ALL):
                admin_tenants.add(tid)
                continue
            visible = await svc.visible_resource_ids(
                user_id=user_id,
                tenant_id=tid,
                resource_type="collection",
                permission="read",
            )
            if visible is None:
                unrestricted.add(tid)
            else:
                granted[tid] = visible
        is_admin_user = await self.is_admin(user_id)
        result: set[int] = set()
        for cid, dbid, inherit, col_class in columns:
            cid = int(cid)
            dbid = int(dbid)
            tid = db_tenant.get(dbid)
            if tid is not None:
                effective = max_classification(
                    db_classification.get(dbid), col_class
                )
                clearance = await self._clearance_for_access(
                    user_id, tid, db_id=dbid, permission="read"
                )
                if not policy_engine.clearance_allows(clearance, effective):
                    continue
            if dbid in break_glass_collections:
                result.add(cid)
                continue
            if tid is None:
                if (inherit and dbid in accessible_dbs) or is_admin_user:
                    result.add(cid)
                continue
            if tid in admin_tenants or tid in unrestricted:
                result.add(cid)
                continue
            if str(cid) in granted.get(tid, set()):
                result.add(cid)
                continue
            if inherit and dbid in accessible_dbs:
                result.add(cid)
        return result

    # ═══ 密级管理（强制条件） ═══
    async def set_resource_classification(
        self,
        user_id: int,
        resource_type: str,
        resource_id: str,
        classification: str,
    ) -> dict:
        """设置资源密级：需 manage 权限 + 足够 clearance；子级不得低于父级密级。"""
        from uuid import UUID  # noqa: PLC0415

        try:
            target = normalize_classification(classification)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if resource_type not in ("database", "collection", "document"):
            raise HTTPException(
                status_code=422, detail="只支持设置知识库/集合/文档密级（分块随文档）"
            )
        tenant_id: int | None = None
        effective = target
        if resource_type == "database":
            try:
                db_id = int(resource_id)
            except (TypeError, ValueError) as exc:
                raise HTTPException(status_code=422, detail="知识库 ID 不合法") from exc
            database = await self.relation_db.get(Database, db_id)
            if database is None:
                raise HTTPException(status_code=404, detail="知识库不存在")
            await self.require_manage_database(user_id, database.name)
            located = await self._locate_database(database.name)
            tenant_id = (
                int(located[1]) if located and located[1] is not None else None
            )
            if tenant_id is not None and not await self._clearance_allows(
                user_id,
                tenant_id,
                max_classification(database.classification, target),
            ):
                raise HTTPException(
                    status_code=403, detail="当前 clearance 不足以设置该密级"
                )
            database.classification = target
            effective = target
            row = database
            stored_id = str(database.id)
        elif resource_type == "collection":
            try:
                col_id = int(resource_id)
            except (TypeError, ValueError) as exc:
                raise HTTPException(status_code=422, detail="集合 ID 不合法") from exc
            info = await self._collection_info_by_id(col_id)
            if info is None:
                raise HTTPException(status_code=404, detail="集合不存在")
            await self.require_manage_collection(user_id, info["collection_name"])
            parent = info["database_classification"]
            if classification_rank(target) < classification_rank(parent):
                raise HTTPException(
                    status_code=422,
                    detail=f"密级不能低于所属知识库密级 {parent}（禁止降级写入）",
                )
            tenant_id = info["tenant_id"]
            if tenant_id is not None and not await self._clearance_allows(
                user_id,
                tenant_id,
                max_classification(info["classification"], target),
            ):
                raise HTTPException(
                    status_code=403, detail="当前 clearance 不足以设置该密级"
                )
            row = await self.relation_db.get(Collection, col_id)
            if row is None:
                raise HTTPException(status_code=404, detail="集合不存在")
            row.classification = target
            effective = max_classification(parent, target)
            stored_id = str(col_id)
        else:
            try:
                doc_uuid = UUID(str(resource_id))
            except (TypeError, ValueError) as exc:
                raise HTTPException(status_code=422, detail="文档 ID 不合法") from exc
            info = await self._document_info(doc_uuid)
            if info is None:
                raise HTTPException(status_code=404, detail="文档不存在")
            await self.require_manage_document(user_id, info["document_id"])
            parent = info["collection"]["classification"]
            if classification_rank(target) < classification_rank(parent):
                raise HTTPException(
                    status_code=422,
                    detail=f"密级不能低于所属集合密级 {parent}（禁止降级写入）",
                )
            tenant_id = info["collection"]["tenant_id"]
            if tenant_id is not None and not await self._clearance_allows(
                user_id,
                tenant_id,
                max_classification(info["classification"], target),
            ):
                raise HTTPException(
                    status_code=403, detail="当前 clearance 不足以设置该密级"
                )
            row = await self.relation_db.get(Document, doc_uuid)
            if row is None:
                raise HTTPException(status_code=404, detail="文档不存在")
            row.classification = target
            effective = max_classification(parent, target)
            stored_id = str(doc_uuid)
        if resource_type == "database" and target == "restricted":
            # 受限密级默认禁止跨租户共享：已存在的待接受/生效中合同立即撤销。
            from src.models import (  # noqa: PLC0415
                PluginAudit,
                ShareContract,
                ShareContractKey,
            )

            now = datetime.now(timezone.utc)
            contracts = (
                await self.relation_db.execute(
                    select(ShareContract).where(
                        ShareContract.resource_type == "database",
                        ShareContract.resource_id == stored_id,
                        ShareContract.status.in_(("pending", "active")),
                    )
                )
            ).scalars().all()
            for contract in contracts:
                contract.status = "revoked"
                contract.revoked_by = user_id
                contract.revoked_at = now
                contract.revoke_reason = "classification_restricted"
                await self.relation_db.execute(
                    update(ShareContractKey)
                    .where(
                        ShareContractKey.contract_id == contract.id,
                        ShareContractKey.revoked_at.is_(None),
                    )
                    .values(
                        revoked_at=now,
                        revoke_reason="classification_restricted",
                    )
                )
                await self._bump_acl_epoch(int(contract.grantee_tenant_id))
                self.relation_db.add(
                    PluginAudit(
                        tenant_id=int(contract.owner_tenant_id),
                        user_id=user_id,
                        profile="share",
                        action="revoke_by_classification",
                        target=str(contract.id)[:255],
                        status="ok",
                        detail={"classification": target},
                    )
                )
        await self._bump_acl_epoch(tenant_id)
        await self.relation_db.commit()
        return {
            "resource_type": resource_type,
            "resource_id": stored_id,
            "tenant_id": tenant_id,
            "classification": target,
            "effective_classification": effective,
        }

    # ═══ 资源过滤 ═══
    async def get_accessible_databases(self, user_id: int):
        ids = await accessible_database_ids(self.relation_db, user_id)
        query = select(Database, Tenant.name).outerjoin(
            Tenant, Tenant.database_id == Database.id
        )
        if ids is not None:
            if not ids:
                return []
            query = query.where(Database.id.in_(ids))
        result = await self.relation_db.execute(query.order_by(Database.name))
        return self._rows(result.all())

    @staticmethod
    def _rows(pairs):
        return [
            {
                "id": db.id,
                "name": db.name,
                "description": db.description,
                "is_active": db.is_active,
                "tenant_name": tenant_name,
            }
            for db, tenant_name in pairs
        ]

    async def _database_tenant_id(self, database_id: int) -> int | None:
        row = await self.relation_db.execute(
            select(func.coalesce(Database.tenant_id, Tenant.id))
            .outerjoin(Tenant, Tenant.database_id == Database.id)
            .where(Database.id == database_id)
        )
        val = row.scalar_one_or_none()
        return int(val) if val is not None else None

    async def _bump_acl_epoch(self, tenant_id: int | None) -> None:
        if tenant_id is None:
            return
        await self.relation_db.execute(
            update(Tenant)
            .where(Tenant.id == tenant_id)
            .values(acl_epoch=func.coalesce(Tenant.acl_epoch, 0) + 1)
        )

    async def set_database_permission(
        self,
        user_id: int,
        database_id: int,
        can_read: bool = True,
        can_write: bool = False,
        can_manage: bool = False,
    ):
        user = await self.relation_db.get(User, user_id)
        if user is None:
            raise HTTPException(status_code=404, detail="用户不存在")
        database = await self.relation_db.get(Database, database_id)
        if database is None:
            raise HTTPException(status_code=404, detail="知识库不存在")
        # 权限位单调：manage ⊃ write ⊃ read；不允许 write/manage 但不可读。
        can_write = bool(can_write or can_manage)
        can_read = bool(can_read or can_write)
        if not can_read:
            raise HTTPException(
                status_code=422, detail="至少授予读取权限；撤销授权请使用删除接口"
            )
        result = await self.relation_db.execute(
            select(UserDatabasePermission).where(
                UserDatabasePermission.user_id == user_id,
                UserDatabasePermission.database_id == database_id,
            )
        )
        perm = result.scalar_one_or_none()
        if perm:
            perm.can_read = can_read
            perm.can_write = can_write
            perm.can_manage = can_manage
        else:
            perm = UserDatabasePermission(
                user_id=user_id,
                database_id=database_id,
                can_read=can_read,
                can_write=can_write,
                can_manage=can_manage,
            )
            self.relation_db.add(perm)
        await self._bump_acl_epoch(await self._database_tenant_id(database_id))
        await self.relation_db.commit()
        return perm

    async def remove_database_permission(self, user_id: int, database_id: int):
        result = await self.relation_db.execute(
            select(UserDatabasePermission).where(
                UserDatabasePermission.user_id == user_id,
                UserDatabasePermission.database_id == database_id,
            )
        )
        perm = result.scalar_one_or_none()
        if perm:
            tenant_id = await self._database_tenant_id(database_id)
            await self.relation_db.delete(perm)
            await self._bump_acl_epoch(tenant_id)
            await self.relation_db.commit()
        return True


def get_permission_service(relation_db: AsyncSession = Depends(get_relation_db)):
    return PermissionService(relation_db=relation_db)
