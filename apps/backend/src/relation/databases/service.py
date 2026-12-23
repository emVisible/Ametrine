from fastapi import Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy.orm import joinedload
from src.client import get_relation_db
from src.models import Database, Tenant


class DatabaseService:
    def __init__(self, relation_db: AsyncSession):
        self.relation_db = relation_db

    async def database_create_service(
        self, name: str, description: str, tenant_id: int = None
    ):
        existing = await self.database_get_service(name)
        if existing:
            raise HTTPException(status_code=400, detail="Database already exists")

        database = Database(name=name, description=description)
        self.relation_db.add(database)
        await self.relation_db.flush()

        if tenant_id:
            result = await self.relation_db.execute(
                select(Tenant).where(Tenant.id == tenant_id)
            )
            tenant = result.scalar_one_or_none()
            if tenant:
                database.tenant_id = tenant.id
                # 旧单库绑定仅用于兼容读取；已有库时不覆盖，允许多个库归属同一租户。
                if tenant.database_id is None:
                    tenant.database_id = database.id

        await self.relation_db.commit()
        await self.relation_db.refresh(database)
        return database

    async def _rows(self, databases, tenants_by_db: dict[int, str]):
        return [
            {
                "id": db.id,
                "name": db.name,
                "description": db.description,
                "is_active": db.is_active,
                "tenant_name": tenants_by_db.get(db.id),
            }
            for db in databases
        ]

    async def _tenant_names_by_database_id(self):
        """一次查完「哪个租户绑了哪个库」，替掉列表接口里每行一次的 Tenant 查询。"""
        result = await self.relation_db.execute(
            select(Tenant.database_id, Tenant.name).where(
                Tenant.database_id.is_not(None)
            )
        )
        return {row[0]: row[1] for row in result.all()}

    async def database_get_all_service(self):
        result = await self.relation_db.execute(select(Database))
        tenants_by_db = await self._tenant_names_by_database_id()
        return await self._rows(result.scalars().all(), tenants_by_db)

    async def database_get_all_for_user(self, user_id: int):
        """返回用户可访问的数据库列表。

        判定口径来自 accessible_database_ids —— 与 can_read_database、概览统计共用一个函数，
        否则就会出现「列表里看不到、但提问时却能检索到」的分裂。
        """
        from src.user.permissions.service import (  # noqa: PLC0415
            PermissionService,
            accessible_database_ids,
        )

        ids = await accessible_database_ids(self.relation_db, user_id)
        query = select(Database)
        if ids is not None:
            if not ids:
                return []
            query = query.where(Database.id.in_(ids))
        result = await self.relation_db.execute(query.order_by(Database.name))
        databases = list(result.scalars().all())
        tenants_by_db = await self._tenant_names_by_database_id()
        perm = PermissionService(self.relation_db)
        rows = await self._rows(databases, tenants_by_db)
        for row, db in zip(rows, databases):
            row["can_write"] = await perm.can_write_database(user_id, db.name)
            row["can_manage"] = await perm.can_manage_database(user_id, db.name)
        return rows

    async def database_get_service(self, name: str):
        result = await self.relation_db.execute(
            select(Database, Tenant.name)
            .outerjoin(Tenant, (Tenant.database_id == Database.id) | (Tenant.id == Database.tenant_id))
            .where(Database.name == name)
        )
        row = result.first()
        if not row:
            return None
        db, tenant_name = row
        return {
            "id": db.id,
            "name": db.name,
            "description": db.description,
            "is_active": db.is_active,
            "tenant_name": tenant_name,
        }

    async def database_get_by_id_service(self, db_id: int):
        if db_id is None:
            return None
        result = await self.relation_db.execute(
            select(Database)
            .where(Database.id == db_id)
            .options(joinedload(Database.tenant))
        )
        db = result.scalar_one_or_none()
        return db.name if db else None

    async def database_delete_service(self, name: str):
        # 原来这里把 database_get_service() 返回的 **字典** 交给 session.delete()，
        # 而 AsyncSession.delete() 只接受映射实例 —— 删除知识库与创建失败的回滚都会炸。
        result = await self.relation_db.execute(
            select(Database).where(Database.name == name)
        )
        db = result.scalar_one_or_none()
        if not db:
            raise HTTPException(status_code=404, detail="Database not found")
        # tenant.database_id 外键指向本行，先解绑再删，否则 400 而不是干净删除。
        tenant_result = await self.relation_db.execute(
            select(Tenant).where(Tenant.database_id == db.id)
        )
        bound_tenants = list(tenant_result.scalars().all())
        tenant_ids = {int(t.id) for t in bound_tenants}
        if db.tenant_id is not None:
            tenant_ids.add(int(db.tenant_id))
        await self._purge_database_acl(db, tenant_ids)
        for tenant in bound_tenants:
            tenant.database_id = None
        await self.relation_db.delete(db)
        await self.relation_db.commit()

    async def _purge_database_acl(self, db, tenant_ids: set[int]) -> None:
        """删除知识库前清理其子树（库/集合/文档/分块）的 ACL relation 并递增 epoch。"""
        from src.models import Collection, Document, DocumentChunk  # noqa: PLC0415
        from src.user.permissions.authz import purge_resource_relations  # noqa: PLC0415
        from src.user.permissions.service import PermissionService  # noqa: PLC0415

        if not tenant_ids:
            return
        col_ids = (
            await self.relation_db.execute(
                select(Collection.id).where(Collection.database_id == db.id)
            )
        ).scalars().all()
        doc_rows = (
            await self.relation_db.execute(
                select(Document.id)
                .join(Collection, Collection.id == Document.collection_id)
                .where(Collection.database_id == db.id)
            )
        ).scalars().all()
        chunk_rows = (
            await self.relation_db.execute(
                select(DocumentChunk.doc_id, DocumentChunk.id)
                .join(Document, Document.id == DocumentChunk.doc_id)
                .join(Collection, Collection.id == Document.collection_id)
                .where(Collection.database_id == db.id)
            )
        ).all()
        for tenant_id in tenant_ids:
            await purge_resource_relations(
                self.relation_db,
                tenant_id=tenant_id,
                resource_type="database",
                resource_ids=[str(db.id)],
            )
            if col_ids:
                await purge_resource_relations(
                    self.relation_db,
                    tenant_id=tenant_id,
                    resource_type="collection",
                    resource_ids=[str(cid) for cid in col_ids],
                )
            if doc_rows:
                await purge_resource_relations(
                    self.relation_db,
                    tenant_id=tenant_id,
                    resource_type="document",
                    resource_ids=[str(doc_id) for doc_id in doc_rows],
                )
            if chunk_rows:
                await purge_resource_relations(
                    self.relation_db,
                    tenant_id=tenant_id,
                    resource_type="chunk",
                    resource_ids=[
                        PermissionService.chunk_resource_id(str(doc_id), int(chunk_id))
                        for doc_id, chunk_id in chunk_rows
                    ],
                )


def get_database_service(relation_db: AsyncSession = Depends(get_relation_db)):
    return DatabaseService(relation_db=relation_db)
