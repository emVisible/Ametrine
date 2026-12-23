# src/permissions/service.py
from datetime import datetime, timezone

from fastapi import Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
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
            bound = (
                await relation_db.execute(
                    select(Tenant.database_id).where(
                        Tenant.id == row.tenant_id, Tenant.database_id.is_not(None)
                    )
                )
            ).scalar_one_or_none()
            if bound is not None:
                ids.add(int(bound))
        elif row.scope_type == "database" and row.scope_id:
            try:
                ids.add(int(row.scope_id))
            except (TypeError, ValueError):
                continue
    return ids


async def accessible_database_ids(relation_db: AsyncSession, user_id: int):
    """这个用户能读哪些知识库；返回集合（不再是 admin → None 全放行）。

    口径：直接授权（can_read）+ 租户成员绑定库 + legacy user.tenant_id 绑定库
    + 有效 break-glass（限时/审计）+ 管理员对未绑定租户的遗留库的兼容可见；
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

    member_result = await relation_db.execute(
        select(TenantMember.tenant_id).where(TenantMember.user_id == user_id)
    )
    tenant_ids = [row[0] for row in member_result.all()]
    if tenant_ids:
        # 归属列在 Tenant.database_id 上，Database 侧没有 tenant_id
        bound_result = await relation_db.execute(
            select(Tenant.database_id).where(
                Tenant.id.in_(tenant_ids), Tenant.database_id.is_not(None)
            )
        )
        ids.update(int(row[0]) for row in bound_result.all())

    # 旧口径：只有 user.tenant_id、没有 TenantMember 行的历史数据也要算进来
    if user.tenant_id is not None:
        legacy_result = await relation_db.execute(
            select(Tenant.database_id).where(
                Tenant.id == user.tenant_id, Tenant.database_id.is_not(None)
            )
        )
        ids.update(int(row[0]) for row in legacy_result.all())

    ids.update(await _active_break_glass_database_ids(relation_db, user_id))

    # 兼容迁移期：没有归属任何租户的遗留知识库仍由管理员维护；绑定租户的库需成员/授权/break-glass。
    if is_admin_(user):
        bound_subq = select(Tenant.database_id).where(Tenant.database_id.is_not(None))
        unbound = (
            await relation_db.execute(
                select(Database.id).where(Database.id.not_in(bound_subq))
            )
        ).scalars().all()
        ids.update(int(item) for item in unbound)
    return ids


class PermissionService:
    def __init__(self, relation_db: AsyncSession):
        self.relation_db = relation_db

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
        result = await self.relation_db.execute(
            select(TenantMember).where(
                TenantMember.user_id == user_id,
                TenantMember.tenant_id == tenant_id,
            )
        )
        return result.scalar_one_or_none() is not None

    # ═══ 定位 ═══
    async def _locate_database(self, database_name: str):
        """按名字一次取回 (database_id, tenant_id)。

        两件事：归属关系存在 Tenant.database_id 上，Database 侧没有 tenant_id 列；
        而 db.tenant 这类关系属性在 AsyncSession 里未预加载就访问会抛 MissingGreenlet。
        """
        result = await self.relation_db.execute(
            select(Database.id, Tenant.id)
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
        db_id, tenant_id = located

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
            if await self.is_tenant_member(user_id, tenant_id):
                return True
            # 非成员（如平台管理员）只能靠显式 break-glass 读取
            return await self._authz_check(user_id, int(tenant_id), int(db_id), "read")

        # 3. 未绑定租户的遗留库：管理员仍可维护（迁移期兼容）
        return await self.is_admin(user_id)

    async def can_write_database(self, user_id: int, database_name: str) -> bool:
        located = await self._locate_database(database_name)
        if not located:
            return False
        db_id, tenant_id = located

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
            # 租户 owner/admin 可以写；其余由租户内 relation/manage 决定
            if await self.is_tenant_admin(user_id, tenant_id):
                return True
            return await self._authz_check(user_id, int(tenant_id), int(db_id), "write")

        # 未绑定租户的遗留库：管理员仍可维护
        return await self.is_admin(user_id)

    async def can_manage_database(self, user_id: int, database_name: str) -> bool:
        """数据库权限管理：租户 owner/admin、持 can_manage 直授、或 relation manage；
        未绑定租户的遗留库由管理员管理。平台管理员对租户绑定库没有默认旁路。"""
        located = await self._locate_database(database_name)
        if not located:
            return False
        db_id, tenant_id = located
        if tenant_id and await self.is_tenant_admin(user_id, tenant_id):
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

    # ═══ 集合权限（继承数据库） ═══
    async def can_access_collection(
        self, user_id: int, collection_name: str, require_write: bool = False
    ) -> bool:
        from sqlalchemy.orm import joinedload

        result = await self.relation_db.execute(
            select(Collection)
            .where(Collection.name == collection_name)
            .options(joinedload(Collection.database))
        )
        col = result.scalar_one_or_none()
        if not col:
            return False
        if require_write:
            return await self.can_write_database(user_id, col.database.name)
        return await self.can_read_database(user_id, col.database.name)

    # ═══ 文档权限（继承集合 → 数据库） ═══
    async def can_access_document(
        self, user_id: int, document_id: str, require_write: bool = False
    ) -> bool:
        # 原来文档 → 集合 → 库 三次往返才拿到一个 db.name，这里一条 join 取回。
        result = await self.relation_db.execute(
            select(Database.name)
            .join(Collection, Collection.database_id == Database.id)
            .join(Document, Document.collection_id == Collection.id)
            .where(Document.id == document_id)
        )
        row = result.first()
        if not row:
            return False
        if require_write:
            return await self.can_write_database(user_id, row[0])
        return await self.can_read_database(user_id, row[0])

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
            await self.relation_db.delete(perm)
            await self.relation_db.commit()
        return True


def get_permission_service(relation_db: AsyncSession = Depends(get_relation_db)):
    return PermissionService(relation_db=relation_db)
