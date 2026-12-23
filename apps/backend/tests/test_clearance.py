"""P4：密级/clearance 强制条件（路径最高密级、管理/检索下推、共享与撤销）。"""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.authz_policy import policy_engine
from src.config import postgre_addr
from src.models import (
    Base,
    BreakGlassRequest,
    Collection,
    Database,
    Document,
    DocumentChunk,
    Role,
    ShareContract,
    ShareContractKey,
    Tenant,
    TenantMember,
    User,
)
from src.personal.service import PersonalService
from src.relation.databases.service import DatabaseService
from src.relation.tenants.service import TenantService
from src.share.service import ShareContractService
from src.user.permissions.authz import AuthzService
from src.user.permissions.service import PermissionService, accessible_database_ids
from src.vector.documents.acl import doc_ids_filter_expr


def _with_db(callback):
    schema = f"test_clearance_{uuid.uuid4().hex[:8]}"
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


async def _seed(factory, *, with_confidential_db: bool = True):
    async with factory() as db:
        db.add_all([Role(id=1, name="user"), Role(id=3, name="admin")])
        await db.flush()
        t = Tenant(name=f"team-{uuid.uuid4().hex[:6]}", mode="knowledge")
        t2 = Tenant(name=f"other-{uuid.uuid4().hex[:6]}", mode="knowledge")
        db.add_all([t, t2])
        await db.flush()
        owner = User(
            name=f"owner-{uuid.uuid4().hex[:6]}",
            password="x",
            role_id=1,
            is_active=True,
            token_version=0,
            personal_tenant_id=t.id,
            tenant_id=t.id,
        )
        member = User(
            name=f"member-{uuid.uuid4().hex[:6]}",
            password="x",
            role_id=1,
            is_active=True,
            token_version=0,
            personal_tenant_id=t.id,
            tenant_id=t.id,
        )
        outsider = User(
            name=f"outsider-{uuid.uuid4().hex[:6]}",
            password="x",
            role_id=1,
            is_active=True,
            token_version=0,
            personal_tenant_id=t2.id,
            tenant_id=t2.id,
        )
        platform_admin = User(
            name=f"admin-{uuid.uuid4().hex[:6]}",
            password="x",
            role_id=3,
            is_active=True,
            token_version=0,
            personal_tenant_id=t2.id,
            tenant_id=t2.id,
        )
        db.add_all([owner, member, outsider, platform_admin])
        await db.flush()
        db.add_all(
            [
                TenantMember(
                    tenant_id=t.id, user_id=owner.id, role="owner"
                ),
                TenantMember(
                    tenant_id=t.id, user_id=member.id, role="member"
                ),
                TenantMember(
                    tenant_id=t2.id, user_id=outsider.id, role="owner"
                ),
            ]
        )
        kb = Database(
            name=f"kb-{uuid.uuid4().hex[:8]}", description="", tenant_id=t.id
        )
        kb_conf = Database(
            name=f"kb-conf-{uuid.uuid4().hex[:8]}",
            description="",
            tenant_id=t.id,
            classification="confidential",
        ) if with_confidential_db else None
        db.add_all([row for row in (kb, kb_conf) if row is not None])
        await db.flush()
        col = Collection(
            name=f"col-{uuid.uuid4().hex[:8]}",
            database_id=kb.id,
            description="",
        )
        db.add(col)
        col_conf = None
        if kb_conf is not None:
            col_conf = Collection(
                name=f"col-conf-{uuid.uuid4().hex[:8]}",
                database_id=kb_conf.id,
                description="",
            )
            db.add(col_conf)
        await db.flush()
        doc_public = Document(
            title="public",
            uploader="owner",
            collection_id=col.id,
            classification="public",
        )
        doc_internal = Document(
            title="internal",
            uploader="owner",
            collection_id=col.id,
            classification="internal",
        )
        doc_conf = Document(
            title="confidential",
            uploader="owner",
            collection_id=col.id,
            classification="confidential",
        )
        db.add_all([doc_public, doc_internal, doc_conf])
        await db.flush()
        chunks = {
            "public": DocumentChunk(
                doc_id=doc_public.id, content="public chunk", enabled=True
            ),
            "internal": DocumentChunk(
                doc_id=doc_internal.id, content="internal chunk", enabled=True
            ),
            "conf": DocumentChunk(
                doc_id=doc_conf.id, content="confidential chunk", enabled=True
            ),
        }
        db.add_all(list(chunks.values()))
        await db.commit()
        for row in (
            t, t2, owner, member, outsider, platform_admin, kb, kb_conf, col,
            doc_public, doc_internal, doc_conf, col_conf,
        ):
            if row is not None:
                await db.refresh(row)
        for chunk in chunks.values():
            await db.refresh(chunk)
        return SimpleNamespace(
            tenant=t,
            other_tenant=t2,
            owner=owner,
            member=member,
            outsider=outsider,
            platform_admin=platform_admin,
            kb=kb,
            kb_conf=kb_conf,
            col=col,
            col_conf=col_conf,
            doc_public=doc_public,
            doc_internal=doc_internal,
            doc_conf=doc_conf,
            chunks=chunks,
        )


def _require_denied(exc: HTTPException, code: int):
    return exc.status_code == code


def test_classification_clearance_enforced_across_access_and_downgrade_guard():
    async def run(factory):
        seed = await _seed(factory)
        async with factory() as db:
            owner = await db.get(User, seed.owner.id)
            member = await db.get(User, seed.member.id)
            kb = await db.get(Database, seed.kb.id)
            col = await db.get(Collection, seed.col.id)
            doc = await db.get(Document, seed.doc_internal.id)
            chunk = await db.get(DocumentChunk, seed.chunks["internal"].id)
            tenants = TenantService(db, DatabaseService(db))
            perm = PermissionService(db)

            # 初始（internal/internal）成员可读、仅 owner 可写/管理
            assert await perm.can_read_database(member.id, kb.name)
            assert await perm.can_access_collection(member.id, col.name)
            assert await perm.can_access_document(member.id, str(doc.id))
            assert await perm.can_access_chunk(member.id, doc.id, chunk.id)
            assert not await perm.can_write_database(member.id, kb.name)
            assert await perm.can_write_database(owner.id, kb.name)

            # owner 自身 internal clearance 不能把库升到 confidential（强制条件）
            with pytest.raises(HTTPException) as denied:
                await perm.set_resource_classification(
                    owner.id, "database", str(kb.id), "confidential"
                )
            assert _require_denied(denied.value, 403)

            updated = await tenants.update_member(
                seed.tenant.id, owner.id, clearance="confidential"
            )
            assert updated["clearance"] == "confidential"
            perm = PermissionService(db)
            result = await perm.set_resource_classification(
                owner.id, "database", str(kb.id), "confidential"
            )
            assert result["classification"] == "confidential"
            assert result["effective_classification"] == "confidential"

            # member 仍 internal：库/集合/文档/分块全部拒绝，即使显式授权也不能绕过
            await AuthzService(db).grant(
                tenant_id=seed.tenant.id,
                resource_type="document",
                resource_id=str(doc.id),
                relation="read",
                subject_type="user",
                subject_id=member.id,
                created_by=owner.id,
            )
            perm = PermissionService(db)
            assert not await perm.can_read_database(member.id, kb.name)
            assert not await perm.can_access_collection(member.id, col.name)
            assert not await perm.can_access_document(member.id, str(doc.id))
            assert not await perm.can_access_chunk(member.id, doc.id, chunk.id)
            assert not await perm.can_write_database(member.id, kb.name)
            assert not await perm.can_manage_database(member.id, kb.name)
            assert await perm.filter_chunk_hits(
                member.id,
                [{"doc_id": str(doc.id), "chunk_id": chunk.id}],
            ) == []

            # 提高 member clearance 后恢复可读（ACL 仍独立生效）
            await tenants.update_member(
                seed.tenant.id, member.id, clearance="confidential"
            )
            perm = PermissionService(db)
            assert await perm.can_read_database(member.id, kb.name)
            assert await perm.can_access_collection(member.id, col.name)
            assert await perm.can_access_document(member.id, str(doc.id))
            assert await perm.can_access_chunk(member.id, doc.id, chunk.id)
            assert len(
                await perm.filter_chunk_hits(
                    member.id,
                    [{"doc_id": str(doc.id), "chunk_id": chunk.id}],
                )
            ) == 1

            # 子级密级不得低于父级（防止降级写入）
            with pytest.raises(HTTPException) as low_col:
                await perm.set_resource_classification(
                    owner.id, "collection", str(col.id), "public"
                )
            assert _require_denied(low_col.value, 422)
            with pytest.raises(HTTPException) as low_doc:
                await perm.set_resource_classification(
                    owner.id, "document", str(doc.id), "public"
                )
            assert _require_denied(low_doc.value, 422)

            # 文档升到 restricted 需 owner 具备 restricted clearance
            with pytest.raises(HTTPException) as low_owner:
                await perm.set_resource_classification(
                    owner.id, "document", str(doc.id), "restricted"
                )
            assert _require_denied(low_owner.value, 403)
            await tenants.update_member(
                seed.tenant.id, owner.id, clearance="restricted"
            )
            perm = PermissionService(db)
            raised = await perm.set_resource_classification(
                owner.id, "document", str(doc.id), "restricted"
            )
            assert raised["effective_classification"] == "restricted"
            assert await perm.can_access_document(owner.id, str(doc.id))

            # 降低自己 clearance 后即便 owner/admin 也无法越权读取
            await tenants.update_member(
                seed.tenant.id, owner.id, clearance="confidential"
            )
            perm = PermissionService(db)
            assert await perm.can_read_database(owner.id, kb.name)
            assert not await perm.can_access_document(owner.id, str(doc.id))
            assert not await perm.can_access_chunk(owner.id, doc.id, chunk.id)
            assert await perm.filter_chunk_hits(
                owner.id,
                [{"doc_id": str(doc.id), "chunk_id": chunk.id}],
            ) == []

    _with_db(run)


def test_classification_prefilters_and_accessible_ids_apply_to_admins_and_break_glass():
    async def run(factory):
        seed = await _seed(factory)
        async with factory() as db:
            owner = await db.get(User, seed.owner.id)
            admin = await db.get(User, seed.platform_admin.id)
            kb = await db.get(Database, seed.kb.id)
            kb_conf = await db.get(Database, seed.kb_conf.id)
            col = await db.get(Collection, seed.col.id)
            tenants = TenantService(db, DatabaseService(db))
            perm = PermissionService(db)

            # owner 是租户 owner（kb.read_all），但 internal clearance 仍过滤掉 confidential 文档
            allowed = await perm.allowed_document_ids_for_source(
                owner.id, kb.name, col.name
            )
            assert allowed is not None
            assert set(allowed) == {
                str(seed.doc_public.id), str(seed.doc_internal.id)
            }
            expr = await perm.chunk_filter_for_source(owner.id, kb.name, col.name)
            assert expr == doc_ids_filter_expr(sorted(allowed))

            # 库级可见性/集合可见性同样受 clearance 强制
            ids = await accessible_database_ids(db, owner.id)
            assert kb.id in ids and kb_conf.id not in ids
            cols = await perm.accessible_collection_ids(owner.id)
            assert col.id in cols and seed.col_conf.id not in cols

            # 提高 clearance 后无需过滤，汇总为 None
            await tenants.update_member(
                seed.tenant.id, owner.id, clearance="confidential"
            )
            perm = PermissionService(db)
            assert await perm.allowed_document_ids_for_source(
                owner.id, kb.name, col.name
            ) is None
            assert await perm.chunk_filter_for_source(
                owner.id, kb.name, col.name
            ) is None
            ids = await accessible_database_ids(db, owner.id)
            assert kb.id in ids and kb_conf.id in ids
            cols = await perm.accessible_collection_ids(owner.id)
            assert col.id in cols and seed.col_conf.id in cols

            # 平台管理员 break-glass：仍受 clearance 强制；默认 internal 仅能读 internal 及以下
            db.add(
                BreakGlassRequest(
                    tenant_id=seed.tenant.id,
                    operator_user_id=admin.id,
                    scope_type="tenant",
                    reason="紧急排障测试",
                    status="approved",
                    approved_by=seed.owner.id,
                    approved_at=datetime.now(timezone.utc),
                    expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
                )
            )
            await db.commit()
            perm = PermissionService(db)
            assert await perm.can_access_document(admin.id, str(seed.doc_internal.id))
            assert not await perm.can_access_document(admin.id, str(seed.doc_conf.id))
            assert await perm.chunk_filter_for_source(admin.id, kb.name, col.name) == (
                doc_ids_filter_expr(
                    sorted(
                        [
                            str(seed.doc_public.id),
                            str(seed.doc_internal.id),
                        ]
                    )
                )
            )

    _with_db(run)


def test_personal_bootstrap_sets_restricted_clearance():
    async def run(factory):
        async with factory() as db:
            db.add(Role(id=1, name="user"))
            user = User(
                name=f"personal-{uuid.uuid4().hex[:6]}",
                password="x",
                role_id=1,
                is_active=True,
                token_version=0,
            )
            db.add(user)
            await db.commit()
            await db.refresh(user)
            result = await PersonalService(db).bootstrap(user.id)
            member = (
                await db.execute(
                    select(TenantMember).where(
                        TenantMember.tenant_id == result["tenant_id"],
                        TenantMember.user_id == user.id,
                    )
                )
            ).scalar_one()
            assert member.role == "owner"
            assert member.clearance == "restricted"
            assert policy_engine.clearance_allows(
                member.clearance, "restricted"
            )

    _with_db(run)


def test_restricted_classification_blocks_and_revokes_cross_tenant_share():
    async def run(factory):
        async with factory() as db:
            db.add_all([Role(id=1, name="user"), Role(id=3, name="admin")])
            await db.flush()
            owner_tenant = Tenant(
                name=f"owner-t-{uuid.uuid4().hex[:6]}", mode="knowledge"
            )
            grantee_tenant = Tenant(
                name=f"grantee-t-{uuid.uuid4().hex[:6]}", mode="knowledge"
            )
            db.add_all([owner_tenant, grantee_tenant])
            await db.flush()
            owner = User(
                name=f"owner-{uuid.uuid4().hex[:6]}",
                password="x",
                role_id=1,
                is_active=True,
                token_version=0,
                personal_tenant_id=owner_tenant.id,
                tenant_id=owner_tenant.id,
            )
            grantee = User(
                name=f"grantee-{uuid.uuid4().hex[:6]}",
                password="x",
                role_id=1,
                is_active=True,
                token_version=0,
                personal_tenant_id=grantee_tenant.id,
                tenant_id=grantee_tenant.id,
            )
            db.add_all([owner, grantee])
            await db.flush()
            db.add_all(
                [
                    TenantMember(
                        tenant_id=owner_tenant.id, user_id=owner.id, role="owner"
                    ),
                    TenantMember(
                        tenant_id=grantee_tenant.id,
                        user_id=grantee.id,
                        role="owner",
                    ),
                ]
            )
            kb = Database(
                name=f"kb-{uuid.uuid4().hex[:8]}",
                description="",
                tenant_id=owner_tenant.id,
            )
            db.add(kb)
            await db.commit()
            for row in (owner_tenant, grantee_tenant, owner, grantee, kb):
                await db.refresh(row)
            tenants = TenantService(db, DatabaseService(db))
            service = ShareContractService(db)
            perm = PermissionService(db)

            # 先以 internal 建立生效的可信共享
            created = await service.create_contract(
                owner,
                grantee_tenant_id=grantee_tenant.id,
                resource_type="database",
                resource_id=str(kb.id),
                mode="trusted_local_node",
                scopes=["read"],
            )
            await service.accept_contract(grantee, created["id"])
            assert await perm.can_read_database(grantee.id, kb.name)

            # 库升 confidential：owner clearance 需提升；grantee internal 不可读，提升后可读
            await tenants.update_member(
                owner_tenant.id, owner.id, clearance="confidential"
            )
            perm = PermissionService(db)
            await perm.set_resource_classification(
                owner.id, "database", str(kb.id), "confidential"
            )
            perm = PermissionService(db)
            assert not await perm.can_read_database(grantee.id, kb.name)
            await tenants.update_member(
                grantee_tenant.id, grantee.id, clearance="confidential"
            )
            perm = PermissionService(db)
            assert await perm.can_read_database(grantee.id, kb.name)

            # owner 升 restricted 并把库设 restricted：已有合同立即撤销、密钥撤销，新共享被拒
            await tenants.update_member(
                owner_tenant.id, owner.id, clearance="restricted"
            )
            perm = PermissionService(db)
            await perm.set_resource_classification(
                owner.id, "database", str(kb.id), "restricted"
            )
            contract = await db.get(ShareContract, created["id"])
            assert contract.status == "revoked"
            assert contract.revoke_reason == "classification_restricted"
            keys = (
                await db.execute(
                    select(ShareContractKey).where(
                        ShareContractKey.contract_id == contract.id
                    )
                )
            ).scalars().all()
            assert keys and all(k.revoked_at is not None for k in keys)
            with pytest.raises(HTTPException) as blocked:
                await ShareContractService(db).create_contract(
                    owner,
                    grantee_tenant_id=grantee_tenant.id,
                    resource_type="database",
                    resource_id=str(kb.id),
                    mode="trusted_local_node",
                    scopes=["read"],
                )
            assert _require_denied(blocked.value, 403)

    _with_db(run)
