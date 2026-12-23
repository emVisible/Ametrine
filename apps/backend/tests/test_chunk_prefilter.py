"""分块级 ACL 向量查询前下推：复用 doc_id/chunk_id 标量表达式（不连 Milvus）。"""

from __future__ import annotations

import asyncio
import uuid

from sqlalchemy import text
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
from src.user.permissions.service import PermissionService
from src.vector.documents.acl import build_source_filters


def _with_db(callback):
    schema = f"test_chunk_pre_{uuid.uuid4().hex[:8]}"
    base = make_url(postgre_addr)
    admin = create_async_engine(base)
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
                await conn.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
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


async def _seed(db):
    db.add_all([Role(id=1, name="user"), Role(id=3, name="admin")])
    await db.flush()
    tenant = Tenant(name=f"t-{uuid.uuid4().hex[:6]}", mode="knowledge")
    db.add(tenant)
    await db.flush()
    database = Database(name=f"kb-{uuid.uuid4().hex[:6]}", tenant_id=tenant.id)
    db.add(database)
    await db.flush()
    collection = Collection(name=f"col-{uuid.uuid4().hex[:6]}", database_id=database.id)
    db.add(collection)
    await db.flush()
    normal = Document(
        id=uuid.uuid4(), title="normal", uploader="owner", collection_id=collection.id
    )
    private = Document(
        id=uuid.uuid4(), title="private", uploader="owner",
        collection_id=collection.id, inherit_acl=False,
    )
    db.add_all([normal, private])
    await db.flush()
    chunks = {
        "c1": DocumentChunk(id=11, doc_id=normal.id, content="c1", enabled=True),
        "c2": DocumentChunk(id=12, doc_id=normal.id, content="c2", enabled=True, inherit_acl=False),
        "c3": DocumentChunk(id=13, doc_id=normal.id, content="c3", enabled=True, inherit_acl=False),
        "c4": DocumentChunk(id=14, doc_id=private.id, content="c4", enabled=True),
        "c5": DocumentChunk(id=15, doc_id=private.id, content="c5", enabled=True),
        "c6": DocumentChunk(id=16, doc_id=private.id, content="c6", enabled=True, inherit_acl=False),
    }
    db.add_all(list(chunks.values()))
    await db.flush()
    owner = User(
        name=f"owner-{uuid.uuid4().hex[:6]}", password="x", role_id=1,
        is_active=True, token_version=0, tenant_id=tenant.id,
    )
    member = User(
        name=f"member-{uuid.uuid4().hex[:6]}", password="x", role_id=1,
        is_active=True, token_version=0, tenant_id=tenant.id,
    )
    outsider = User(
        name=f"out-{uuid.uuid4().hex[:6]}", password="x", role_id=1,
        is_active=True, token_version=0,
    )
    db.add_all([owner, member, outsider])
    await db.flush()
    db.add_all(
        [
            TenantMember(tenant_id=tenant.id, user_id=owner.id, role="owner"),
            TenantMember(tenant_id=tenant.id, user_id=member.id, role="member"),
        ]
    )
    # 显式分块授权：c3（可见文档内的独立分块）、c4/c6（不可见文档内的分块）
    authz = AuthzService(db)
    for doc_id, chunk_id in (
        (normal.id, chunks["c3"].id),
        (private.id, chunks["c4"].id),
        (private.id, chunks["c6"].id),
    ):
        await authz.grant(
            tenant_id=tenant.id,
            resource_type="chunk",
            resource_id=f"{doc_id}:{chunk_id}",
            relation="read",
            subject_type="user",
            subject_id=member.id,
            created_by=owner.id,
        )
    await db.commit()
    return {
        "tenant": tenant, "database": database, "collection": collection,
        "normal": normal, "private": private, "chunks": chunks,
        "owner": owner, "member": member, "outsider": outsider,
    }


def test_chunk_level_acls_are_pushed_to_milvus_filter_expression():
    async def run(factory):
        async with factory() as db:
            f = await _seed(db)
            perm = PermissionService(db)
            member = f["member"]
            expr = await perm.chunk_filter_for_source(
                member.id, f["database"].name, f["collection"].name
            )
            normal_id = str(f["normal"].id)
            expected = (
                f'(doc_id in ["{normal_id}"] and chunk_id not in [12]) '
                "or chunk_id in [14, 16]"
            )
            assert expr == expected
            filters = await build_source_filters(
                perm, member.id, [(f["database"].name, f["collection"].name)]
            )
            assert filters[(f["database"].name, f["collection"].name)] == expected

            # 租户管理员无需过滤；非成员/错配来源直接无结果
            assert await perm.chunk_filter_for_source(
                f["owner"].id, f["database"].name, f["collection"].name
            ) is None
            assert await perm.chunk_filter_for_source(
                f["outsider"].id, f["database"].name, f["collection"].name
            ) == ""
            assert await perm.chunk_filter_for_source(
                member.id, "wrong-db", f["collection"].name
            ) == ""

            # 没有独立文档/独立分块时恢复 None（不增加查询过滤）
            clean_col = Collection(
                name=f"clean-{uuid.uuid4().hex[:6]}", database_id=f["database"].id
            )
            db.add(clean_col)
            await db.flush()
            clean_doc = Document(
                id=uuid.uuid4(), title="clean", uploader="owner",
                collection_id=clean_col.id,
            )
            db.add(clean_doc)
            await db.flush()
            db.add(DocumentChunk(id=21, doc_id=clean_doc.id, content="clean", enabled=True))
            await db.commit()
            assert await perm.chunk_filter_for_source(
                member.id, f["database"].name, clean_col.name
            ) is None

    _with_db(run)
