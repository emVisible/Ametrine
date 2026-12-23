"""P2 知识库层级 ACL：集合独立权限 / 文档例外 / 分块 ACL / 继承与 acl_epoch。"""

from __future__ import annotations

import asyncio
import uuid

import pytest
from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.config import postgre_addr
from src.models import (
    Base,
    Collection,
    Database,
    Document,
    DocumentChunk,
    Role,
    Tenant,
    TenantMember,
    User,
)
from src.user.permissions.authz import AuthzService
from src.user.permissions.service import PermissionService, accessible_database_ids


def _with_db(callback):
    schema = f"test_kb_acl_{uuid.uuid4().hex[:8]}"
    base = make_url(postgre_addr)
    admin = create_async_engine(base, poolclass=None)
    engine = create_async_engine(
        base,
        connect_args={"server_settings": {"search_path": f"{schema},public"}},
    )
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async def run():
        async with admin.begin() as conn:
            await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
        try:
            async with engine.begin() as conn:
                await conn.run_sync(
                    lambda sync_conn: Base.metadata.create_all(
                        sync_conn, checkfirst=False
                    )
                )
            return await callback(factory)
        finally:
            await engine.dispose()
            async with admin.begin() as conn:
                await conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            await admin.dispose()

    return asyncio.run(run())


async def _fixture(db):
    db.add_all([Role(id=1, name="user"), Role(id=3, name="admin")])
    await db.flush()
    tenant = Tenant(name=f"kb-team-{uuid.uuid4().hex[:6]}", mode="knowledge")
    db.add(tenant)
    await db.flush()
    database = Database(name=f"kb-{uuid.uuid4().hex[:6]}", description="kb", tenant_id=tenant.id)
    db.add(database)
    await db.flush()
    tenant.database_id = database.id
    collection = Collection(name=f"col-{uuid.uuid4().hex[:6]}", database_id=database.id)
    db.add(collection)
    await db.flush()
    document = Document(
        id=uuid.uuid4(), title="doc.md", uploader="owner", collection_id=collection.id
    )
    db.add(document)
    await db.flush()
    chunk = DocumentChunk(
        id=1, doc_id=document.id, content="secret chunk", enabled=True
    )
    db.add(chunk)
    await db.flush()
    owner = User(name=f"owner-{uuid.uuid4().hex[:6]}", password="x", role_id=1,
                 is_active=True, token_version=0, tenant_id=tenant.id)
    member = User(name=f"member-{uuid.uuid4().hex[:6]}", password="x", role_id=1,
                  is_active=True, token_version=0, tenant_id=tenant.id)
    outsider = User(name=f"out-{uuid.uuid4().hex[:6]}", password="x", role_id=1,
                    is_active=True, token_version=0)
    db.add_all([owner, member, outsider])
    await db.flush()
    db.add(TenantMember(tenant_id=tenant.id, user_id=owner.id, role="owner"))
    db.add(TenantMember(tenant_id=tenant.id, user_id=member.id, role="member"))
    await db.commit()
    return {
        "tenant": tenant, "database": database, "collection": collection,
        "document": document, "chunk": chunk,
        "owner": owner, "member": member, "outsider": outsider,
    }


def test_collection_document_chunk_acl_inheritance_and_epoch():
    async def run(factory):
        async with factory() as db:
            f = await _fixture(db)
            perm = PermissionService(db)
            authz = AuthzService(db)
            owner, member, outsider = f["owner"], f["member"], f["outsider"]
            db_name = f["database"].name
            col_name = f["collection"].name
            doc_id = f["document"].id
            chunk_id = f["chunk"].id
            tenant_id = f["tenant"].id

            # 租户成员默认可读继承链上的 KB/集合/文档/分块；写仍限制在库写权限（成员只有读）
            assert await perm.can_read_database(member.id, db_name) is True
            assert await perm.can_access_collection(member.id, col_name) is True
            assert await perm.can_access_document(member.id, doc_id) is True
            assert await perm.can_access_chunk(member.id, doc_id, chunk_id) is True
            assert await perm.can_access_collection(member.id, col_name, require_write=True) is False
            assert await perm.can_access_document(member.id, doc_id, require_write=True) is False
            # 非成员不可读
            assert await perm.can_access_collection(outsider.id, col_name) is False
            assert await perm.can_access_document(outsider.id, doc_id) is False
            assert await perm.can_access_chunk(outsider.id, doc_id, chunk_id) is False

            # 集合独立权限：切断继承后普通成员失去访问，租户管理员仍可管理
            col = await db.get(Collection, f["collection"].id)
            col.inherit_acl = False
            await db.commit()
            epoch0 = (await db.get(Tenant, tenant_id)).acl_epoch
            assert await perm.can_access_collection(member.id, col_name) is False
            assert await perm.can_access_document(member.id, doc_id) is False
            assert await perm.can_access_chunk(member.id, doc_id, chunk_id) is False
            assert await perm.can_access_collection(owner.id, col_name) is True
            assert await perm.can_access_document(owner.id, doc_id) is True
            assert await perm.accessible_collection_ids(member.id) == set()
            assert f["collection"].id in await perm.accessible_collection_ids(owner.id)

            # 给成员集合 read 授权：集合/文档/分块恢复可读，写仍不行；acl_epoch 自增
            await authz.grant(
                tenant_id=tenant_id, resource_type="collection",
                resource_id=str(f["collection"].id), relation="read",
                subject_type="user", subject_id=member.id, created_by=owner.id,
            )
            await db.refresh(f["tenant"])
            assert f["tenant"].acl_epoch > epoch0
            assert await perm.can_access_collection(member.id, col_name) is True
            assert await perm.can_access_document(member.id, doc_id) is True
            assert await perm.can_access_chunk(member.id, doc_id, chunk_id) is True
            assert f["collection"].id in await perm.accessible_collection_ids(member.id)

            # 文档例外：独立文档只认自身授权；分块继承文档
            doc = await db.get(Document, doc_id)
            doc.inherit_acl = False
            await db.commit()
            assert await perm.can_access_document(member.id, doc_id) is False
            assert await perm.can_access_chunk(member.id, doc_id, chunk_id) is False
            await authz.grant(
                tenant_id=tenant_id, resource_type="document",
                resource_id=str(doc_id), relation="write",
                subject_type="user", subject_id=member.id, created_by=owner.id,
            )
            assert await perm.can_access_document(member.id, doc_id, require_write=True) is True
            assert await perm.can_access_document(member.id, doc_id, permission="manage") is False
            assert await perm.can_access_chunk(member.id, doc_id, chunk_id, require_write=True) is True

            # 分块 ACL：独立分块只认分块 relation（write 蕴含 read）
            ch = await db.get(DocumentChunk, chunk_id)
            ch.inherit_acl = False
            await db.commit()
            assert await perm.can_access_chunk(member.id, doc_id, chunk_id) is False
            assert await perm.can_access_document(member.id, doc_id) is True
            chunk_rid = PermissionService.chunk_resource_id(str(doc_id), chunk_id)
            await authz.grant(
                tenant_id=tenant_id, resource_type="chunk",
                resource_id=chunk_rid, relation="read",
                subject_type="user", subject_id=member.id, created_by=owner.id,
            )
            assert await perm.can_access_chunk(member.id, doc_id, chunk_id) is True
            assert await perm.can_access_chunk(member.id, doc_id, chunk_id, require_write=True) is False
            # 组授权：把 outsider 加入租户（并切到该租户为活动租户）再放进组，授予分块 write
            db.add(TenantMember(tenant_id=tenant_id, user_id=outsider.id, role="member"))
            outsider.tenant_id = tenant_id
            await db.commit()
            group = await authz.create_group(tenant_id=tenant_id, name="editors", created_by=owner.id)
            await authz.add_group_member(tenant_id=tenant_id, group_id=group.id, user_id=outsider.id)
            await authz.grant(
                tenant_id=tenant_id, resource_type="chunk",
                resource_id=chunk_rid, relation="write",
                subject_type="group", subject_id=group.id, created_by=owner.id,
            )
            assert await perm.can_access_chunk(outsider.id, doc_id, chunk_id, require_write=True) is True
            # 独立分块撤权后立即失败
            await authz.revoke(
                tenant_id=tenant_id, resource_type="chunk", resource_id=chunk_rid,
                subject_type="user", subject_id=member.id,
            )
            assert await perm.can_access_chunk(member.id, doc_id, chunk_id) is False

            # 撤销集合级授权后：独立集合不再出现在可见集合列表，文档/分块访问也失效
            await authz.revoke(
                tenant_id=tenant_id, resource_type="collection",
                resource_id=str(f["collection"].id), relation="read",
                subject_type="user", subject_id=member.id,
            )
            assert f["collection"].id not in await perm.accessible_collection_ids(member.id)
            assert await perm.can_access_collection(member.id, col_name) is False
            assert await perm.can_access_chunk(member.id, doc_id, chunk_id) is False

    _with_db(run)


def test_database_tenant_id_and_multiple_kbs():
    async def run(factory):
        async with factory() as db:
            db.add(Role(id=1, name="user"))
            await db.flush()
            tenant = Tenant(name=f"multi-{uuid.uuid4().hex[:6]}", mode="knowledge")
            db.add(tenant)
            await db.flush()
            kb1 = Database(name=f"kb1-{uuid.uuid4().hex[:6]}", description="", tenant_id=tenant.id)
            kb2 = Database(name=f"kb2-{uuid.uuid4().hex[:6]}", description="", tenant_id=tenant.id)
            db.add_all([kb1, kb2])
            await db.flush()
            tenant.database_id = kb1.id  # 旧单库绑定只指向第一个
            user = User(name=f"u-{uuid.uuid4().hex[:6]}", password="x", role_id=1,
                        is_active=True, token_version=0, tenant_id=tenant.id)
            db.add(user)
            await db.flush()
            db.add(TenantMember(tenant_id=tenant.id, user_id=user.id, role="member"))
            await db.commit()
            ids = await accessible_database_ids(db, user.id)
            assert {kb1.id, kb2.id} <= ids
            perm = PermissionService(db)
            assert await perm.can_read_database(user.id, kb1.name) is True
            assert await perm.can_read_database(user.id, kb2.name) is True

    _with_db(run)
