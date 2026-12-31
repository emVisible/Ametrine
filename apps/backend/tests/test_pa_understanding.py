"""PAOS Wave 6：项目理解簇（Project Understanding Cluster）后端测试。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import uuid
from datetime import datetime, timezone

import httpx
import pytest
from fastapi import HTTPException
from jose import jwt
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from main import app
from src.agent.runtime_context import build_runtime_context
from src.client import get_relation_db
from src.config import algorithm, postgre_addr, secret_key
from src.models import (
    Base,
    BuildSession,
    BuildWorkspace,
    PaProjectLog,
    PaProjectState,
    PaProjectUnderstanding,
    Role,
    ShareContract,
    Tenant,
    TenantMember,
    User,
)
from src.pa import understanding as u
from src.pa.project_context import build_project_brief
from src.pa.project_service import PaProjectService
from src.pa.project_state import append_project_log
from src.pa.understanding_service import UnderstandingService
from src.paos.eval import build_baseline
from src.share.service import ShareContractService
from src.user.permissions.authz import AuthzService


def _with_db(callback):
    schema = f"test_pa_understanding_{uuid.uuid4().hex[:8]}"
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


async def _make_actor(db, tag: str, *, role_id: int):
    tenant = Tenant(name=f"{tag}-{uuid.uuid4().hex[:6]}", mode="personal")
    db.add(tenant)
    await db.flush()
    user = User(
        name=f"{tag}-{uuid.uuid4().hex[:6]}",
        password="x",
        role_id=role_id,
        is_active=True,
        token_version=0,
        personal_tenant_id=tenant.id,
        tenant_id=tenant.id,
    )
    db.add(user)
    await db.flush()
    db.add(TenantMember(tenant_id=tenant.id, user_id=user.id, role="owner"))
    await db.flush()
    return user, tenant


async def _seed(factory, tmp_path):
    (tmp_path / "src").mkdir(parents=True, exist_ok=True)
    (tmp_path / "docs").mkdir(parents=True, exist_ok=True)
    (tmp_path / "src" / "core.py").write_text("VERSION = 1\n", encoding="utf-8")
    (tmp_path / "docs" / "plan.md").write_text("# plan\n", encoding="utf-8")
    async with factory() as db:
        db.add(Role(id=1, name="user"))
        await db.flush()
        owner, t_owner = await _make_actor(db, "owner", role_id=1)
        workspace = BuildWorkspace(
            id=uuid.uuid4(),
            tenant_id=t_owner.id,
            user_id=owner.id,
            name="理解簇项目",
            path=str(tmp_path),
            root_path=str(tmp_path),
            slug=f"understanding-{uuid.uuid4().hex[:6]}",
            capabilities={},
            meta={"managed": True},
        )
        db.add(workspace)
        await db.flush()
        session = BuildSession(
            id=uuid.uuid4(),
            workspace_id=workspace.id,
            tenant_id=t_owner.id,
            user_id=owner.id,
            title="持续理解会话",
            kind="build",
            status="idle",
        )
        db.add(session)
        checkpoint = PaProjectLog(
            workspace_id=workspace.id,
            user_id=owner.id,
            tenant_id=t_owner.id,
            kind="checkpoint",
            status="applied",
            summary="初始检查点",
            payload={},
            source={},
            actor="system",
        )
        db.add(checkpoint)
        await db.commit()
        for obj in (owner, workspace, session, checkpoint):
            await db.refresh(obj)
        return {
            "owner": owner,
            "tenant": t_owner,
            "workspace": workspace,
            "session": session,
            "checkpoint": checkpoint,
        }


async def _make_candidate(db, workspace, owner, *, text_body: str, path: str):
    file_hash = u.hash_workspace_file(workspace, path)
    claim_id = uuid.uuid4()
    now = datetime.now(timezone.utc)
    payload = {
        "claim_id": str(claim_id),
        "kind": "gotcha",
        "text": text_body,
        "scope": {"type": "path", "value": path},
        "evidence": [{"type": "file", "path": path, "sha256": file_hash}],
        "depends_on": [{"path": path, "sha256": file_hash}],
        "verification": "inferred",
        "origin": "llm",
        "model_meta": {"job_id": "test-job"},
        "confirmed_by": None,
        "confirmed_at": None,
        "valid_from": now.isoformat(),
    }
    await append_project_log(
        db,
        workspace_id=workspace.id,
        user_id=owner.id,
        tenant_id=workspace.tenant_id,
        kind="understanding",
        status="candidate",
        summary=text_body,
        payload=payload,
        source={"type": "test_candidate"},
        actor="agent",
        dedupe_key=None,
        rebuild=False,
    )
    await u.rebuild_project_understanding(db, workspace.id, commit=True)
    return str(claim_id)


def test_understanding_cluster_lifecycle_stale_brief_runtime_share_eval(tmp_path):
    async def run(factory):
        seed = await _seed(factory, tmp_path)
        async with factory() as db:
            owner = await db.get(User, seed["owner"].id)
            workspace = await db.get(BuildWorkspace, seed["workspace"].id)
            session = await db.get(BuildSession, seed["session"].id)
            service = UnderstandingService(db)
            core_file = tmp_path / "src" / "core.py"
            expected_hash = hashlib.sha256(core_file.read_bytes()).hexdigest()

            created = await service.create_manual(
                owner,
                str(workspace.id),
                kind="architecture",
                text="核心版本常量位于 src/core.py，由 VERSION 控制。",
                scope={"type": "path", "value": "src/core.py"},
                evidence=[{"type": "file", "path": "src/core.py"}],
            )
            assert created["status"] == "active"
            assert created["verification"] == "evidenced"
            assert created["stale"] is False and created["freshness"] == "fresh"
            assert created["depends_on"] == [
                {"path": "src/core.py", "sha256": expected_hash}
            ]
            assert str(tmp_path) not in json.dumps(created)

            listed = await service.list_claims(owner, str(workspace.id))
            assert listed["total"] == 1
            assert listed["items"][0]["id"] == created["id"]
            filtered = await service.list_claims(
                owner,
                str(workspace.id),
                scope_type="path",
                scope_value="src/core.py",
                kind="architecture",
                q="VERSION",
            )
            assert filtered["total"] == 1
            assert (
                await service.list_claims(
                    owner, str(workspace.id), kind="gotcha"
                )
            )["total"] == 0

            brief = await build_project_brief(db, workspace.id, workspace=workspace)
            assert "核心版本常量位于 src/core.py" in brief["text"]
            assert brief["sections"]["understandings"]
            runtime = await build_runtime_context(
                db, owner, session_id=str(session.id), section="project"
            )
            assert "核心版本常量位于 src/core.py" in runtime["project_context"]
            assert runtime["project_understanding"][0]["id"] == created["id"]

            # invalid inputs and path/secret security
            for kwargs, expected in [
                (
                    {
                        "kind": "bad",
                        "text": "x",
                        "scope": {"type": "repo", "value": "repo"},
                        "evidence": [{"type": "file", "path": "src/core.py"}],
                    },
                    422,
                ),
                (
                    {
                        "kind": "gotcha",
                        "text": "api_key: sk-1234567890abcdefghij",
                        "scope": {"type": "repo", "value": "repo"},
                        "evidence": [{"type": "file", "path": "src/core.py"}],
                    },
                    422,
                ),
                (
                    {
                        "kind": "gotcha",
                        "text": "绝对路径不能作为证据",
                        "scope": {"type": "repo", "value": "repo"},
                        "evidence": [{"type": "file", "path": "/etc/passwd"}],
                    },
                    422,
                ),
                (
                    {
                        "kind": "gotcha",
                        "text": "越界路径不能作为证据",
                        "scope": {"type": "repo", "value": "repo"},
                        "evidence": [{"type": "file", "path": "../outside.txt"}],
                    },
                    422,
                ),
                (
                    {
                        "kind": "gotcha",
                        "text": "不存在的证据文件",
                        "scope": {"type": "repo", "value": "repo"},
                        "evidence": [{"type": "file", "path": "missing.py"}],
                    },
                    422,
                ),
                (
                    {
                        "kind": "gotcha",
                        "text": "无证据",
                        "scope": {"type": "repo", "value": "repo"},
                        "evidence": [],
                    },
                    422,
                ),
                (
                    {
                        "kind": "gotcha",
                        "text": "非法 scope",
                        "scope": {"type": "bad", "value": "x"},
                        "evidence": [{"type": "file", "path": "src/core.py"}],
                    },
                    422,
                ),
                (
                    {
                        "kind": "gotcha",
                        "text": "配置文件在 /Users/thawn/secret/config.json 中",
                        "scope": {"type": "repo", "value": "repo"},
                        "evidence": [{"type": "file", "path": "src/core.py"}],
                    },
                    422,
                ),
                (
                    {
                        "kind": "gotcha",
                        "text": "scope 不允许本地绝对路径",
                        "scope": {"type": "symbol", "value": "~/secret.py"},
                        "evidence": [{"type": "file", "path": "src/core.py"}],
                    },
                    422,
                ),
                (
                    {
                        "kind": "gotcha",
                        "text": "非文件证据 ref 不允许本地绝对路径",
                        "scope": {"type": "repo", "value": "repo"},
                        "evidence": [{"type": "test", "ref": "/Users/thawn/test.log"}],
                    },
                    422,
                ),
            ]:
                with pytest.raises(HTTPException) as invalid:
                    await service.create_manual(owner, str(workspace.id), **kwargs)
                assert invalid.value.status_code == expected, kwargs
            link = tmp_path / "link.py"
            link.symlink_to(core_file)
            with pytest.raises(HTTPException) as symlink:
                await service.create_manual(
                    owner,
                    str(workspace.id),
                    kind="gotcha",
                    text="符号链接不能作为证据",
                    scope={"type": "path", "value": "link.py"},
                    evidence=[{"type": "file", "path": "link.py"}],
                )
            assert symlink.value.status_code == 422
            assert u.contains_local_absolute_path("配置在 /Users/thawn/x")
            assert not u.contains_local_absolute_path("接口见 https://example.com/api/pa")

            # log evidence validation + valid log evidence
            with pytest.raises(HTTPException) as bad_log:
                await service.create_manual(
                    owner,
                    str(workspace.id),
                    kind="command",
                    text="测试命令来自检查点",
                    scope={"type": "repo", "value": "repo"},
                    evidence=[{"type": "log", "log_id": 999999}],
                )
            assert bad_log.value.status_code == 422
            logged = await service.create_manual(
                owner,
                str(workspace.id),
                kind="command",
                text="运行 pytest -q 前先确认检查点范围。",
                scope={"type": "repo", "value": "repo"},
                evidence=[{"type": "log", "log_id": seed["checkpoint"].id}],
            )
            assert logged["evidence"][0]["type"] == "log"

            # candidate flow: excluded from default/brief until confirmed; reject works
            cand_text = "候选陷阱：测试前需要初始化本地数据库。"
            cand_id = await _make_candidate(
                db, workspace, owner, text_body=cand_text, path="docs/plan.md"
            )
            default_list = await service.list_claims(owner, str(workspace.id))
            assert all(item["id"] != cand_id for item in default_list["items"])
            with_candidates = await service.list_claims(
                owner, str(workspace.id), include_candidates=True
            )
            assert any(
                item["id"] == cand_id and item["status"] == "candidate"
                for item in with_candidates["items"]
            )
            brief = await build_project_brief(db, workspace.id, workspace=workspace)
            assert cand_text not in brief["text"]
            confirmed = await service.confirm(owner, str(workspace.id), cand_id)
            assert confirmed["status"] == "active"
            assert confirmed["verification"] == "inferred"
            with pytest.raises(HTTPException) as twice:
                await service.confirm(owner, str(workspace.id), cand_id)
            assert twice.value.status_code == 409
            brief = await build_project_brief(db, workspace.id, workspace=workspace)
            assert cand_text in brief["text"]

            reject_id = await _make_candidate(
                db,
                workspace,
                owner,
                text_body="候选陷阱：这条会被拒绝。",
                path="docs/plan.md",
            )
            rejected = await service.reject(
                owner, str(workspace.id), reject_id, reason="证据不足"
            )
            assert rejected["status"] == "retracted"
            with pytest.raises(HTTPException) as reject_again:
                await service.reject(owner, str(workspace.id), reject_id)
            assert reject_again.value.status_code == 409

            # stale candidate cannot be confirmed
            stale_cand = await _make_candidate(
                db,
                workspace,
                owner,
                text_body="候选陷阱：确认前文件已变化。",
                path="docs/plan.md",
            )
            (tmp_path / "docs" / "plan.md").write_text("# changed\n", encoding="utf-8")
            with pytest.raises(HTTPException) as stale_confirm:
                await service.confirm(owner, str(workspace.id), stale_cand)
            assert stale_confirm.value.status_code == 409

            # stale active claim disappears from default/brief; supersede/verify/retract
            core_file.write_text("VERSION = 2\n", encoding="utf-8")
            stale_list = await service.list_claims(owner, str(workspace.id))
            assert all(
                item["text"] != "核心版本常量位于 src/core.py，由 VERSION 控制。"
                for item in stale_list["items"]
            )
            with_stale = await service.list_claims(
                owner, str(workspace.id), include_stale=True
            )
            stale_item = next(
                item for item in with_stale["items"] if item["id"] == created["id"]
            )
            assert stale_item["stale"] is True
            assert stale_item["freshness"] == "stale"
            assert stale_item["stale_reason"] == "file_changed:src/core.py"
            brief = await build_project_brief(db, workspace.id, workspace=workspace)
            assert "核心版本常量位于 src/core.py" not in brief["text"]
            with pytest.raises(HTTPException) as stale_verify:
                await service.verify(owner, str(workspace.id), created["id"])
            assert stale_verify.value.status_code == 409

            new_text = "核心版本常量仍位于 src/core.py，当前版本由 VERSION 控制。"
            superseded = await service.supersede(
                owner, str(workspace.id), created["id"], text=new_text
            )
            assert superseded["id"] != created["id"]
            assert superseded["status"] == "active" and superseded["stale"] is False
            old_row = await db.get(PaProjectUnderstanding, uuid.UUID(created["id"]))
            await db.refresh(old_row)
            assert old_row.status == "superseded"
            assert old_row.superseded_by == uuid.UUID(superseded["id"])
            with pytest.raises(HTTPException) as superseded_again:
                await service.supersede(
                    owner, str(workspace.id), created["id"], text="已替代的旧理解不能再次替代。"
                )
            assert superseded_again.value.status_code == 409
            brief = await build_project_brief(db, workspace.id, workspace=workspace)
            assert new_text in brief["text"]
            assert "由 VERSION 控制。" not in brief["text"].replace(new_text, "")

            verified = await service.verify(owner, str(workspace.id), superseded["id"])
            assert verified["verification"] == "verified"
            assert verified["last_verified_at"] is not None
            retracted = await service.retract(
                owner, str(workspace.id), superseded["id"], reason="内容过时"
            )
            assert retracted["status"] == "retracted"
            with pytest.raises(HTTPException) as retract_again:
                await service.retract(owner, str(workspace.id), superseded["id"])
            assert retract_again.value.status_code == 409

            # rebuild projection and project rebuild both reproduce logs
            rebuilt = await u.rebuild_project_understanding(
                db, workspace.id, commit=True
            )
            statuses = {str(row.id): row.status for row in rebuilt}
            assert statuses[created["id"]] == "superseded"
            assert statuses[superseded["id"]] == "retracted"
            await PaProjectService(db).rebuild(owner, str(workspace.id))
            state_after = await db.get(PaProjectUnderstanding, uuid.UUID(superseded["id"]))
            await db.refresh(state_after)
            assert state_after.status == "retracted"

            # share contract exposes only active+fresh understanding
            shared = await service.create_manual(
                owner,
                str(workspace.id),
                kind="pattern",
                text="共享项目里提交前需要运行检查脚本。",
                scope={"type": "repo", "value": "repo"},
                evidence=[{"type": "file", "path": "src/core.py"}],
            )
            grantee, t_grantee = await _make_actor(db, "grantee", role_id=1)
            await db.commit()
            share_service = ShareContractService(db)
            contract = await share_service.create_contract(
                owner,
                grantee_tenant_id=t_grantee.id,
                resource_type="project",
                resource_id=str(workspace.id),
                mode="trusted_local_node",
                scopes=["read"],
            )
            await share_service.accept_contract(grantee, contract["id"])
            cap = await share_service.issue_capability(grantee, contract["id"])
            access = await share_service.access_project(cap["token"], contract["id"])
            ids = {item["id"] for item in access["understanding"]}
            assert shared["id"] in ids
            assert created["id"] not in ids
            assert all(set(item) == {"id", "kind", "text", "scope", "verification"} for item in access["understanding"])
            core_file.write_text("VERSION = 3\n", encoding="utf-8")
            access2 = await share_service.access_project(cap["token"], contract["id"])
            assert all(item["id"] != shared["id"] for item in access2["understanding"])
            assert "共享项目里提交前需要运行检查脚本。" not in access2["brief"]["text"]

            # PAOS eval includes understanding metrics/check
            baseline = await build_baseline(db, owner)
            checks = {item["id"]: item for item in baseline["checks"]}
            assert "understanding_hygiene" in checks
            metrics = baseline["metrics"]["understanding"]
            assert metrics["workspaces"] == 1
            assert metrics["active"] >= 1
            assert metrics["active_no_evidence"] == 0
            assert metrics["stale"] >= 1
            assert checks["understanding_hygiene"]["status"] == "warn"

    _with_db(run)


def test_understanding_permissions_and_no_evidence_eval(tmp_path):
    async def run(factory):
        seed = await _seed(factory, tmp_path)
        async with factory() as db:
            owner = await db.get(User, seed["owner"].id)
            workspace = await db.get(BuildWorkspace, seed["workspace"].id)
            other, _t_other = await _make_actor(db, "other", role_id=1)
            await db.commit()
            service = UnderstandingService(db)
            with pytest.raises(HTTPException) as cross:
                await service.list_claims(other, str(workspace.id))
            assert cross.value.status_code == 404
            with pytest.raises(HTTPException) as cross_create:
                await service.create_manual(
                    other,
                    str(workspace.id),
                    kind="architecture",
                    text="越权写入不应成功",
                    scope={"type": "repo", "value": "repo"},
                    evidence=[{"type": "file", "path": "src/core.py"}],
                )
            assert cross_create.value.status_code == 404

            # 只读共享成员：可读 active+fresh，但不可拉取候选/stale，且 can_write=false
            member = User(
                name=f"member-{uuid.uuid4().hex[:6]}",
                password="x",
                role_id=1,
                is_active=True,
                token_version=0,
                personal_tenant_id=seed["tenant"].id,
                tenant_id=seed["tenant"].id,
            )
            db.add(member)
            await db.flush()
            db.add(
                TenantMember(
                    tenant_id=seed["tenant"].id, user_id=member.id, role="member"
                )
            )
            await AuthzService(db).grant(
                tenant_id=workspace.tenant_id,
                resource_type="workspace",
                resource_id=str(workspace.id),
                relation="read",
                subject_type="user",
                subject_id=member.id,
                created_by=owner.id,
            )
            await db.commit()
            owner_claim = await service.create_manual(
                owner,
                str(workspace.id),
                kind="command",
                text="测试前请先运行项目检查脚本。",
                scope={"type": "repo", "value": "repo"},
                evidence=[{"type": "log", "log_id": seed["checkpoint"].id}],
            )
            member_list = await service.list_claims(member, str(workspace.id))
            assert [item["id"] for item in member_list["items"]] == [owner_claim["id"]]
            for flags in ({"include_candidates": True}, {"include_stale": True}):
                with pytest.raises(HTTPException) as forbidden:
                    await service.list_claims(member, str(workspace.id), **flags)
                assert forbidden.value.status_code == 403
            owner_flags = await service.list_claims(
                owner, str(workspace.id), include_stale=True, include_candidates=True
            )
            assert owner_flags["total"] >= 1
            assert (
                await PaProjectService(db).get_project(owner, str(workspace.id))
            )["can_write"] is True
            assert (
                await PaProjectService(db).get_project(member, str(workspace.id))
            )["can_write"] is False

            # active claim with no evidence is reported as hygiene failure in eval
            bad = PaProjectUnderstanding(
                id=uuid.uuid4(),
                workspace_id=workspace.id,
                kind="gotcha",
                text="无证据 active 不应存在",
                scope={"type": "repo", "value": "repo"},
                evidence=[],
                depends_on=[],
                status="active",
                verification="evidenced",
                origin="manual",
                created_by=owner.id,
            )
            db.add(bad)
            await db.commit()
            baseline = await build_baseline(db, owner)
            checks = {item["id"]: item for item in baseline["checks"]}
            assert baseline["metrics"]["understanding"]["active_no_evidence"] == 1
            assert checks["understanding_hygiene"]["status"] == "fail"

    _with_db(run)


def test_understanding_supersede_serialized_by_workspace_lock(tmp_path):
    async def run(factory):
        seed = await _seed(factory, tmp_path)
        async with factory() as setup:
            owner = await setup.get(User, seed["owner"].id)
            workspace = await setup.get(BuildWorkspace, seed["workspace"].id)
            owner_id = owner.id
            wid = str(workspace.id)
            created = await UnderstandingService(setup).create_manual(
                owner,
                wid,
                kind="architecture",
                text="初始理解：核心版本常量位于 src/core.py。",
                scope={"type": "path", "value": "src/core.py"},
                evidence=[{"type": "file", "path": "src/core.py"}],
            )
            claim_id = created["id"]

        # 会话 1 持有工作区行锁时，另一个会话的 supersede 必须等待而不是并发写出第二个 active。
        async with factory() as holder:
            await u.lock_workspace(holder, uuid.UUID(wid))

            async def do_supersede():
                async with factory() as s2:
                    owner2 = await s2.get(User, owner_id)
                    return await UnderstandingService(s2).supersede(
                        owner2,
                        wid,
                        claim_id,
                        text="串行替代后的新理解：核心版本仍位于 src/core.py。",
                    )

            task = asyncio.create_task(do_supersede())
            await asyncio.sleep(0.2)
            assert task.done() is False
            await holder.commit()
            result = await asyncio.wait_for(task, timeout=10)
            assert result["status"] == "active"
            assert result["id"] != claim_id
        async with factory() as check:
            old_row = await check.get(PaProjectUnderstanding, uuid.UUID(claim_id))
            assert old_row is not None and old_row.status == "superseded"
            assert old_row.superseded_by == uuid.UUID(result["id"])

    _with_db(run)


def _token(user_id: int, tv: int = 0) -> str:
    return jwt.encode({"sub": str(user_id), "tv": int(tv)}, secret_key, algorithm=algorithm)


@pytest.fixture
async def understanding_api(tmp_path):
    schema = f"test_pa_understanding_api_{uuid.uuid4().hex[:8]}"
    base = make_url(postgre_addr)
    admin = create_async_engine(base)
    engine = create_async_engine(
        base,
        connect_args={"server_settings": {"search_path": f"{schema},public"}},
    )
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with admin.begin() as conn:
        await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    async with engine.begin() as conn:
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
        await conn.run_sync(
            lambda sync_conn: Base.metadata.create_all(sync_conn, checkfirst=False)
        )
    seed = await _seed(factory, tmp_path)

    async def override_db():
        async with factory() as db:
            yield db

    app.dependency_overrides[get_relation_db] = override_db
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            yield client, seed, tmp_path
    finally:
        app.dependency_overrides.pop(get_relation_db, None)
        await engine.dispose()
        async with admin.begin() as conn:
            await conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        await admin.dispose()


@pytest.mark.anyio
async def test_understanding_http_api(understanding_api):
    client, seed, tmp_path = understanding_api
    headers = {"Authorization": f"Bearer {_token(seed['owner'].id)}"}
    wid = str(seed["workspace"].id)
    assert (await client.get(f"/api/pa/projects/{wid}/understandings")).status_code == 401
    created = await client.post(
        f"/api/pa/projects/{wid}/understandings",
        headers=headers,
        json={
            "kind": "invariant",
            "text": "所有项目 API 请求都需要携带活动租户上下文。",
            "scope": {"type": "repo", "value": "repo"},
            "evidence": [{"type": "file", "path": "src/core.py"}],
        },
    )
    assert created.status_code == 200, created.text
    claim = created.json()["data"]
    cid = claim["id"]
    assert claim["status"] == "active" and claim["stale"] is False
    listed = await client.get(
        f"/api/pa/projects/{wid}/understandings?kind=invariant&q=租户",
        headers=headers,
    )
    assert listed.status_code == 200
    assert listed.json()["data"]["items"][0]["id"] == cid
    verified = await client.post(
        f"/api/pa/projects/{wid}/understandings/{cid}/verify", headers=headers
    )
    assert verified.status_code == 200
    assert verified.json()["data"]["verification"] == "verified"
    superseded = await client.post(
        f"/api/pa/projects/{wid}/understandings/{cid}/supersede",
        headers=headers,
        json={"text": "更新后的不变量：项目 API 需要活动租户上下文。"},
    )
    assert superseded.status_code == 200, superseded.text
    new_id = superseded.json()["data"]["id"]
    assert new_id != cid
    retracted = await client.post(
        f"/api/pa/projects/{wid}/understandings/{new_id}/retract",
        headers=headers,
        json={"reason": "done"},
    )
    assert retracted.status_code == 200
    assert retracted.json()["data"]["status"] == "retracted"
    rebuilt = await client.post(f"/api/pa/projects/{wid}/rebuild", headers=headers)
    assert rebuilt.status_code == 200
    before = (
        await client.get(
            f"/api/pa/projects/{wid}/brief-preview", headers=headers
        )
    ).json()["data"]
    assert "更新后的不变量" not in before["text"]
    # invalid evidence via HTTP
    bad = await client.post(
        f"/api/pa/projects/{wid}/understandings",
        headers=headers,
        json={
            "kind": "gotcha",
            "text": "越界路径应被拒绝",
            "scope": {"type": "repo", "value": "repo"},
            "evidence": [{"type": "file", "path": "../outside.txt"}],
        },
    )
    assert bad.status_code == 422
    # note 证据：允许知识型项目用来源说明/引用作为证据；同样拒绝绝对路径与空说明
    noted = await client.post(
        f"/api/pa/projects/{wid}/understandings",
        headers=headers,
        json={
            "kind": "domain_rule",
            "text": "客户要求交付物带水印。",
            "scope": {"type": "topic", "value": "交付规范"},
            "evidence": [{"type": "note", "note": "客户邮件 2026-12-20"}],
        },
    )
    assert noted.status_code == 200, noted.text
    noted_claim = noted.json()["data"]
    assert noted_claim["evidence"] == [{"type": "note", "note": "客户邮件 2026-12-20"}]
    assert noted_claim["stale"] is False
    for bad_note in ("", "/Users/someone/secret.pdf", "x" * 201):
        rejected = await client.post(
            f"/api/pa/projects/{wid}/understandings",
            headers=headers,
            json={
                "kind": "domain_rule",
                "text": "非法 note 证据",
                "scope": {"type": "topic", "value": "交付规范"},
                "evidence": [{"type": "note", "note": bad_note}],
            },
        )
        assert rejected.status_code == 422
    openapi = await client.get("/openapi.json")
    methods = openapi.json()["paths"][
        f"/api/pa/projects/{{workspace_id}}/understandings"
    ]
    assert "get" in methods and "post" in methods
