"""本轮 review 回归：break-glass 多库/独立集合可见性、来源校验、ACL 清理、待复核。"""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.build.context import kb_list, list_ref_candidates
from src.config import postgre_addr
from src.models import (
    AuthzRelation,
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
from src.relation.collections.service import CollectionService
from src.relation.databases.service import DatabaseService
from src.relation.documents.controller import recall_test
from src.relation.documents.service import DocumentService
from src.relation.tenants.service import TenantService
from src.user.permissions.authz import AuthzService
from src.user.permissions.authz_controller import (
    InheritIn,
    get_resource_acl,
    list_pending_review,
    list_principals,
    set_inherit_acl,
)
from src.user.permissions.service import PermissionService, accessible_database_ids


def _with_db(callback):
    schema = f"test_acl_review_{uuid.uuid4().hex[:8]}"
    base = make_url(postgre_addr)
    admin_engine = create_async_engine(base, poolclass=None)
    engine = create_async_engine(
        base,
        connect_args={"server_settings": {"search_path": f"{schema},public"}},
    )
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async def run():
        async with admin_engine.begin() as conn:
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
            async with admin_engine.begin() as conn:
                await conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            await admin_engine.dispose()

    return asyncio.run(run())


async def _base_fixture(db):
    db.add_all([Role(id=1, name="user"), Role(id=3, name="admin")])
    await db.flush()
    tenant = Tenant(name=f"t-{uuid.uuid4().hex[:6]}", mode="knowledge")
    db.add(tenant)
    await db.flush()
    owner = User(
        name=f"owner-{uuid.uuid4().hex[:6]}", password="x", role_id=1,
        is_active=True, token_version=0, tenant_id=tenant.id,
    )
    member = User(
        name=f"member-{uuid.uuid4().hex[:6]}", password="x", role_id=1,
        is_active=True, token_version=0, tenant_id=tenant.id,
    )
    admin = User(
        name=f"admin-{uuid.uuid4().hex[:6]}", password="x", role_id=3,
        is_active=True, token_version=0,
    )
    db.add_all([owner, member, admin])
    await db.flush()
    db.add(TenantMember(tenant_id=tenant.id, user_id=owner.id, role="owner"))
    db.add(TenantMember(tenant_id=tenant.id, user_id=member.id, role="member"))
    await db.commit()
    return tenant, owner, member, admin


async def _kb_tree(db, tenant, *, name_suffix="", collection_inherit=True):
    database = Database(
        name=f"kb-{uuid.uuid4().hex[:6]}-{name_suffix}",
        description="",
        tenant_id=tenant.id,
    )
    db.add(database)
    await db.flush()
    collection = Collection(
        name=f"col-{uuid.uuid4().hex[:6]}",
        database_id=database.id,
        inherit_acl=collection_inherit,
    )
    db.add(collection)
    await db.flush()
    document = Document(
        id=uuid.uuid4(), title="doc.md", uploader="owner", collection_id=collection.id
    )
    db.add(document)
    await db.flush()
    chunk = DocumentChunk(doc_id=document.id, content="secret chunk", enabled=True)
    db.add(chunk)
    await db.flush()
    await db.commit()
    return database, collection, document, chunk


def test_break_glass_multi_kb_and_independent_collections():
    async def run(factory):
        async with factory() as db:
            tenant, owner, _member, admin = await _base_fixture(db)
            db1, col1, _d1, _c1 = await _kb_tree(
                db, tenant, name_suffix="one", collection_inherit=True
            )
            db2, col2, _d2, _c2 = await _kb_tree(
                db, tenant, name_suffix="two", collection_inherit=False
            )
            # 旧单库绑定指向 db1；db2 只靠 Database.tenant_id 归属同一租户
            tenant.database_id = db1.id
            await db.commit()
            perm = PermissionService(db)
            svc = AuthzService(db)

            # 平台管理员默认没有租户内容读权限，也看不到任何租户库/独立集合
            assert await accessible_database_ids(db, admin.id) == set()
            assert await perm.accessible_collection_ids(admin.id) == set()

            # 单库范围 break-glass：只放行 db2（含独立集合 col2）
            req = await svc.request_break_glass(
                admin, tenant_id=tenant.id, reason="inspect db2 incident",
                scope_type="database", scope_id=str(db2.id), duration_minutes=20,
            )
            await svc.decide_break_glass(str(req.id), owner, approve=True, ttl_minutes=20)
            assert db2.id in await accessible_database_ids(db, admin.id)
            assert db1.id not in await accessible_database_ids(db, admin.id)
            assert col2.id in await perm.accessible_collection_ids(admin.id)
            assert col1.id not in await perm.accessible_collection_ids(admin.id)
            assert await perm.can_access_collection(admin.id, col2.name) is True
            assert await perm.can_access_collection(admin.id, col1.name) is False

            # 租户范围 break-glass：放行该租户全部库（含多 KB 与独立集合）
            req2 = await svc.request_break_glass(
                admin, tenant_id=tenant.id, reason="tenant-wide incident review",
                scope_type="tenant", duration_minutes=20,
            )
            await svc.decide_break_glass(str(req2.id), owner, approve=True, ttl_minutes=20)
            ids = await accessible_database_ids(db, admin.id)
            assert {db1.id, db2.id} <= ids
            visible = await perm.accessible_collection_ids(admin.id)
            assert {col1.id, col2.id} <= visible

    _with_db(run)


def test_break_glass_database_scope_validates_tenant_and_expiry():
    async def run(factory):
        async with factory() as db:
            tenant, owner, _member, admin = await _base_fixture(db)
            other = Tenant(name=f"other-{uuid.uuid4().hex[:6]}", mode="knowledge")
            db.add(other)
            await db.flush()
            other_db = Database(
                name=f"other-kb-{uuid.uuid4().hex[:6]}", description="",
                tenant_id=other.id,
            )
            db.add(other_db)
            await db.commit()
            svc = AuthzService(db)
            with pytest.raises(HTTPException) as foreign:
                await svc.request_break_glass(
                    admin, tenant_id=tenant.id, reason="wrong tenant database",
                    scope_type="database", scope_id=str(other_db.id),
                )
            assert foreign.value.status_code == 422

            req = await svc.request_break_glass(
                admin, tenant_id=tenant.id, reason="expiry check",
                scope_type="tenant", duration_minutes=10,
            )
            await svc.decide_break_glass(str(req.id), owner, approve=True, ttl_minutes=10)
            req.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            await db.commit()
            assert await accessible_database_ids(db, admin.id) == set()

    _with_db(run)


def test_legacy_user_tenant_fallback_sees_multi_kb():
    async def run(factory):
        async with factory() as db:
            tenant, _owner, _member, _admin = await _base_fixture(db)
            database, collection, _doc, _chunk = await _kb_tree(db, tenant)
            legacy_user = User(
                name=f"legacy-{uuid.uuid4().hex[:6]}", password="x", role_id=1,
                is_active=True, token_version=0, tenant_id=tenant.id,
            )
            db.add(legacy_user)
            await db.flush()
            db.add(TenantMember(tenant_id=tenant.id, user_id=legacy_user.id, role="member"))
            await db.commit()
            assert database.id in await accessible_database_ids(db, legacy_user.id)
            perm = PermissionService(db)
            assert await perm.can_read_database(legacy_user.id, database.name) is True
            assert collection.id in await perm.accessible_collection_ids(legacy_user.id)

    _with_db(run)


def test_source_pair_validation_and_filters():
    async def run(factory):
        async with factory() as db:
            tenant, _owner, member, _admin = await _base_fixture(db)
            db1, col1, doc1, chunk1 = await _kb_tree(db, tenant)
            db2, col2, doc2, chunk2 = await _kb_tree(db, tenant)
            col1.inherit_acl = False
            doc1.inherit_acl = False
            chunk1.inherit_acl = False
            await db.commit()
            perm = PermissionService(db)
            # 成员对本租户继承链可读，但独立集合/文档/分块默认不可读
            assert await perm.can_access_source(member.id, db1.name, col1.name) is False
            assert await perm.can_access_source(member.id, db2.name, col2.name) is True
            # 跨库同名/错配必须拒绝（即使同时给集合授权，也不能换库查询）
            assert await perm.can_access_source(member.id, db2.name, col1.name) is False
            with pytest.raises(HTTPException) as denied:
                await perm.require_read_source(member.id, db2.name, col1.name)
            assert denied.value.status_code == 403
            assert await perm.filter_documents(member.id, [doc1, doc2]) == [doc2]
            assert await perm.filter_chunks(member.id, [chunk1, chunk2]) == [chunk2]

    _with_db(run)


def test_source_prefilter_document_ids_follow_exceptions():
    async def run(factory):
        async with factory() as db:
            tenant, owner, member, _admin = await _base_fixture(db)
            database, collection, normal_doc, _chunk = await _kb_tree(db, tenant)
            independent = Document(
                id=uuid.uuid4(), title="private.md", uploader="owner",
                collection_id=collection.id, inherit_acl=False,
            )
            db.add(independent)
            await db.commit()
            perm = PermissionService(db)
            # 成员：文档级下推只保留继承文档，独立文档不进 Milvus 候选
            allowed = await perm.allowed_document_ids_for_source(
                member.id, database.name, collection.name
            )
            assert allowed == [str(normal_doc.id)]
            # 租户管理员无需过滤
            assert await perm.allowed_document_ids_for_source(
                owner.id, database.name, collection.name
            ) is None
            # 给成员补授独立文档读权限后，全部可见 → 无需过滤
            grant = await AuthzService(db).grant(
                tenant_id=tenant.id, resource_type="document",
                resource_id=str(independent.id), relation="read",
                subject_type="user", subject_id=member.id, created_by=owner.id,
            )
            assert await perm.allowed_document_ids_for_source(
                member.id, database.name, collection.name
            ) is None
            await AuthzService(db).revoke(
                tenant_id=tenant.id, resource_type="document",
                resource_id=str(independent.id), relation="read",
                subject_type="user", subject_id=member.id,
            )
            assert await perm.allowed_document_ids_for_source(
                member.id, database.name, collection.name
            ) == [str(normal_doc.id)]
            # 错配来源不返回任何文档
            assert await perm.allowed_document_ids_for_source(
                member.id, "wrong-db", collection.name
            ) == []
            assert grant.id

    _with_db(run)


def test_build_ref_candidates_and_recall_filter_restricted_content():
    async def run(factory):
        async with factory() as db:
            tenant, owner, member, _admin = await _base_fixture(db)
            database, collection, independent_doc, independent_chunk = await _kb_tree(
                db, tenant
            )
            independent_doc.inherit_acl = False
            independent_chunk.inherit_acl = False
            normal_doc = Document(
                id=uuid.uuid4(), title="public.md", uploader="owner",
                collection_id=collection.id,
            )
            db.add(normal_doc)
            await db.flush()
            normal_chunk = DocumentChunk(
                doc_id=normal_doc.id, content="visible chunk", enabled=True
            )
            db.add(normal_chunk)
            await db.commit()

            # 构建引用候选：独立文档不因集合可读而泄漏给成员
            candidates = await list_ref_candidates(db, member)
            assert [d["title"] for d in candidates["documents"]] == ["public.md"]
            owner_candidates = await list_ref_candidates(db, owner)
            assert {d["title"] for d in owner_candidates["documents"]} == {
                "doc.md", "public.md",
            }
            listed = await kb_list(db, member, database_name=database.name)
            assert [d["title"] for d in listed["documents"]] == ["public.md"]

            # recall：只暴露 vector 返回的受限分块时，过滤后候选与结果都为 0
            class FakeVector:
                async def document_query_service(self, **kwargs):
                    return [
                        {
                            "distance": 0.1,
                            "entity": {
                                "doc_id": str(independent_doc.id),
                                "chunk_id": independent_chunk.id,
                            },
                        }
                    ]

            class FakeLLM:
                def vector_rank(self, hits):
                    return list(hits)

                async def hydrate_texts(self, ranked):
                    return list(ranked)

                async def parse_references(self, ranked):
                    return []

            result = await recall_test(
                collection_name=collection.name,
                database_name=database.name,
                query="secret",
                top_k=5,
                rerank=False,
                current_user=member,
                perm_service=PermissionService(db),
                document_service=None,
                vector_document_service=FakeVector(),
                llm_service=FakeLLM(),
            )
            assert result["candidate_count"] == 0
            assert result["results"] == []

    _with_db(run)


def test_resource_delete_purges_relations_and_bumps_epoch():
    async def run(factory):
        async with factory() as db:
            tenant, owner, member, _admin = await _base_fixture(db)
            database, collection, document, chunk = await _kb_tree(db, tenant)
            authz = AuthzService(db)
            grant = await authz.grant(
                tenant_id=tenant.id, resource_type="chunk",
                resource_id=PermissionService.chunk_resource_id(str(document.id), chunk.id),
                relation="read", subject_type="user", subject_id=member.id,
                created_by=owner.id,
            )
            await db.refresh(tenant)
            epoch0 = tenant.acl_epoch
            # 分块编辑会刷新内容锚点
            doc_service = DocumentService(db)
            await doc_service.chunk_touch_service(
                doc_id=document.id, chunk_id=chunk.id, content="changed chunk"
            )
            row = await db.get(DocumentChunk, chunk.id)
            await db.refresh(row)
            assert row.content == "changed chunk"
            assert row.acl_anchor.get("text_sha256")

            # 删除单块清理其 relation 并递增 epoch
            await doc_service.chunk_delete_row_service(document.id, chunk.id)
            assert await db.get(AuthzRelation, grant.id) is None
            await db.refresh(tenant)
            assert tenant.acl_epoch > epoch0

            # 删除文档清理文档/分块 relation
            doc2 = Document(
                id=uuid.uuid4(), title="doc2.md", uploader="owner",
                collection_id=collection.id,
            )
            db.add(doc2)
            await db.flush()
            chunk2 = DocumentChunk(doc_id=doc2.id, content="c2", enabled=True)
            db.add(chunk2)
            await db.flush()
            await db.commit()
            authz2 = AuthzService(db)
            g_doc = await authz2.grant(
                tenant_id=tenant.id, resource_type="document",
                resource_id=str(doc2.id), relation="read",
                subject_type="user", subject_id=member.id, created_by=owner.id,
            )
            g_chunk = await authz2.grant(
                tenant_id=tenant.id, resource_type="chunk",
                resource_id=PermissionService.chunk_resource_id(str(doc2.id), chunk2.id),
                relation="read", subject_type="user", subject_id=member.id,
                created_by=owner.id,
            )
            await doc_service.document_delete_service(doc2.id)
            assert await db.get(AuthzRelation, g_doc.id) is None
            assert await db.get(AuthzRelation, g_chunk.id) is None

            # 删除集合清理集合/文档/分块 relation
            g_col = await AuthzService(db).grant(
                tenant_id=tenant.id, resource_type="collection",
                resource_id=str(collection.id), relation="manage",
                subject_type="user", subject_id=member.id, created_by=owner.id,
            )
            await CollectionService(db).collection_delete_service(collection.name)
            assert await db.get(AuthzRelation, g_col.id) is None

            # 删除知识库清理库级关系
            db3, col3, doc3, chunk3 = await _kb_tree(db, tenant)
            g_db = await AuthzService(db).grant(
                tenant_id=tenant.id, resource_type="database",
                resource_id=str(db3.id), relation="read",
                subject_type="user", subject_id=member.id, created_by=owner.id,
            )
            await DatabaseService(db).database_delete_service(db3.name)
            assert await db.get(AuthzRelation, g_db.id) is None
            assert await db.get(Database, db3.id) is None

    _with_db(run)


def test_pending_review_and_inherit_resolution():
    async def run(factory):
        async with factory() as db:
            tenant, owner, member, _admin = await _base_fixture(db)
            _database, _collection, document, chunk = await _kb_tree(db, tenant)
            chunk.inherit_acl = False
            chunk.acl_anchor = {
                "text_sha256": "deadbeef",
                "pending_review": True,
                "reason": "rechunk_acl_unmapped",
            }
            await db.commit()
            perm = PermissionService(db)
            pending = await list_pending_review(
                document_id=str(document.id), current_user=owner, db=db,
                perm_service=perm,
            )
            assert [item["chunk_id"] for item in pending] == [chunk.id]
            assert pending[0]["acl_anchor"]["pending_review"] is True
            with pytest.raises(HTTPException) as denied:
                await list_pending_review(
                    document_id=str(document.id), current_user=member, db=db,
                    perm_service=perm,
                )
            assert denied.value.status_code == 403

            authz = AuthzService(db)
            resource_id = PermissionService.chunk_resource_id(str(document.id), chunk.id)
            result = await set_inherit_acl(
                InheritIn(
                    resource_type="chunk", resource_id=resource_id, inherit_acl=True
                ),
                current_user=owner, db=db, perm_service=perm, service=authz,
            )
            assert result["ok"] is True and result["inherit_acl"] is True
            await db.refresh(chunk)
            assert chunk.inherit_acl is True
            assert "pending_review" not in (chunk.acl_anchor or {})
            assert chunk.acl_anchor.get("text_sha256")
            assert await list_pending_review(
                document_id=str(document.id), current_user=owner, db=db,
                perm_service=perm,
            ) == []

    _with_db(run)


def test_acl_metadata_principals_and_group_delete():
    async def run(factory):
        async with factory() as db:
            tenant, owner, member, _admin = await _base_fixture(db)
            database, collection, document, chunk = await _kb_tree(db, tenant)
            perm = PermissionService(db)
            authz = AuthzService(db)
            meta = await get_resource_acl(
                resource_type="collection",
                resource_id=str(collection.id),
                current_user=owner,
                db=db,
                perm_service=perm,
            )
            assert meta["tenant_id"] == tenant.id
            assert meta["inherit_acl"] is True
            assert meta["can_manage"] is True
            chunk_id = PermissionService.chunk_resource_id(str(document.id), chunk.id)
            chunk_meta = await get_resource_acl(
                resource_type="chunk",
                resource_id=chunk_id,
                current_user=owner,
                db=db,
                perm_service=perm,
            )
            assert chunk_meta["inherit_acl"] is True
            with pytest.raises(HTTPException) as denied_meta:
                await get_resource_acl(
                    resource_type="document",
                    resource_id=str(document.id),
                    current_user=member,
                    db=db,
                    perm_service=perm,
                )
            assert denied_meta.value.status_code == 403

            group = await authz.create_group(
                tenant_id=tenant.id, name="reviewers", created_by=owner.id
            )
            await authz.add_group_member(
                tenant_id=tenant.id, group_id=group.id, user_id=member.id
            )
            principals = await list_principals(
                tenant_id=tenant.id,
                current_user=owner,
                db=db,
                service=authz,
            )
            assert {u["id"] for u in principals["users"]} >= {owner.id, member.id}
            assert [g["name"] for g in principals["groups"]] == ["reviewers"]
            assert principals["groups"][0]["members"][0]["user_id"] == member.id
            with pytest.raises(HTTPException) as denied_principals:
                await list_principals(
                    tenant_id=tenant.id,
                    current_user=member,
                    db=db,
                    service=authz,
                )
            assert denied_principals.value.status_code == 403

            # 删除组会清理组主体授权并递增 epoch
            grant = await authz.grant(
                tenant_id=tenant.id,
                resource_type="collection",
                resource_id=str(collection.id),
                relation="read",
                subject_type="group",
                subject_id=group.id,
                created_by=owner.id,
            )
            await db.refresh(tenant)
            epoch0 = tenant.acl_epoch
            await authz.delete_group(tenant_id=tenant.id, group_id=group.id)
            assert await db.get(AuthzRelation, grant.id) is None
            await db.refresh(tenant)
            assert tenant.acl_epoch > epoch0
            assert await authz.list_groups(tenant.id) == []

    _with_db(run)


def test_tenant_visibility_and_members_access():
    async def run(factory):
        async with factory() as db:
            tenant, owner, member, admin = await _base_fixture(db)
            other = Tenant(name=f"other-{uuid.uuid4().hex[:6]}", mode="knowledge")
            db.add(other)
            await db.commit()
            service = TenantService(db, DatabaseService(db))
            seen = await service.get_all_tenants(viewer=member)
            assert [t["id"] for t in seen] == [tenant.id]
            assert {t["id"] for t in await service.get_all_tenants(viewer=admin)} == {
                tenant.id, other.id
            }
            with pytest.raises(HTTPException) as denied:
                await service.get_members(tenant.id, viewer=member)
            assert denied.value.status_code == 403
            assert await service.get_members(tenant.id, viewer=owner)
            with pytest.raises(HTTPException) as denied_other:
                await service.get_members(other.id, viewer=owner)
            assert denied_other.value.status_code == 403

    _with_db(run)
