"""P0：共享 workspace 下会话/主会话/任务/checkpoint 的 viewer 隔离回归。"""

from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.build import service as build_service_module
from src.config import postgre_addr
from src.models import (
    Base,
    BuildSession,
    BuildWorkspace,
    PaTask,
    Role,
    Tenant,
    TenantMember,
    User,
)
from src.mobile import dispatch as mobile_dispatch
from src.mobile import projects as mobile_projects
from src.mobile.auth import MobileContext
from src.pa import project_state
from src.pa.project_service import PaProjectService
from src.pa.service import PaTaskService
from src.user.permissions.authz import AuthzService


async def _noop_record(**kwargs):
    return None


def _with_db(monkeypatch, callback):
    monkeypatch.setattr(build_service_module.activity, "record", _noop_record)
    schema = f"test_session_iso_{uuid.uuid4().hex[:8]}"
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


class _StubSupervisor:
    def __init__(self):
        self.started = []

    async def start_turn(self, user, session_id, prompt, attachments=None, *, mode="queue", **kwargs):
        self.started.append(
            {"user_id": user.id, "session_id": str(session_id), "prompt": prompt}
        )
        return {"run_id": str(uuid.uuid4()), "session_id": str(session_id), "queued": False}


def _activate_tenant(user, tenant_id: int) -> None:
    user.__dict__["_active_tenant_id"] = int(tenant_id)


def test_shared_workspace_session_projections_are_viewer_scoped(monkeypatch, tmp_path):
    async def run(factory):
        async with factory() as db:
            role = Role(name="user")
            db.add(role)
            await db.flush()
            tenant = Tenant(name=f"team-{uuid.uuid4().hex[:6]}", mode="knowledge")
            db.add(tenant)
            await db.flush()
            owner = User(
                name=f"owner-{uuid.uuid4().hex[:6]}",
                password="x",
                role_id=role.id,
                is_active=True,
                token_version=0,
                tenant_id=tenant.id,
            )
            member = User(
                name=f"member-{uuid.uuid4().hex[:6]}",
                password="x",
                role_id=role.id,
                is_active=True,
                token_version=0,
                tenant_id=tenant.id,
            )
            db.add_all([owner, member])
            await db.flush()
            db.add_all(
                [
                    TenantMember(tenant_id=tenant.id, user_id=owner.id, role="owner"),
                    TenantMember(tenant_id=tenant.id, user_id=member.id, role="member"),
                ]
            )
            workspace = BuildWorkspace(
                user_id=owner.id,
                tenant_id=tenant.id,
                name="Shared Repo",
                path=str(tmp_path),
                root_path=str(tmp_path),
                slug=f"shared-{uuid.uuid4().hex[:6]}",
                capabilities={},
                meta={"managed": True},
            )
            db.add(workspace)
            await db.flush()
            await AuthzService(db).grant(
                tenant_id=tenant.id,
                resource_type="workspace",
                resource_id=str(workspace.id),
                relation="write",
                subject_type="user",
                subject_id=member.id,
                created_by=owner.id,
            )
            a_main = BuildSession(
                workspace_id=workspace.id, user_id=owner.id, title="A main", kind="build", status="idle"
            )
            a_hidden = BuildSession(
                workspace_id=workspace.id,
                user_id=owner.id,
                title="A amy hidden",
                kind="build",
                status="idle",
                meta={"surface": "amy"},
            )
            b_main = BuildSession(
                workspace_id=workspace.id, user_id=member.id, title="B main", kind="build", status="idle"
            )
            b_hidden = BuildSession(
                workspace_id=workspace.id,
                user_id=member.id,
                title="B amy hidden",
                kind="build",
                status="idle",
                meta={"surface": "amy"},
            )
            db.add_all([a_main, a_hidden, b_main, b_hidden])
            await db.flush()
            db.add_all(
                [
                    PaTask(
                        user_id=owner.id,
                        tenant_id=tenant.id,
                        title="A work",
                        goal="A goal",
                        workspace_id=workspace.id,
                        session_id=a_main.id,
                    ),
                    PaTask(
                        user_id=member.id,
                        tenant_id=tenant.id,
                        title="B work",
                        goal="B goal",
                        workspace_id=workspace.id,
                        session_id=b_main.id,
                    ),
                ]
            )
            await project_state.append_project_log(
                db,
                workspace_id=workspace.id,
                user_id=owner.id,
                tenant_id=tenant.id,
                session_id=a_main.id,
                kind="checkpoint",
                status="applied",
                summary="A checkpoint",
                payload={"changed_files": ["a.py"]},
                source={"to_seq": 1},
                dedupe_key="iso-cp-a",
            )
            await project_state.append_project_log(
                db,
                workspace_id=workspace.id,
                user_id=member.id,
                tenant_id=tenant.id,
                session_id=b_main.id,
                kind="checkpoint",
                status="applied",
                summary="B checkpoint",
                payload={"changed_files": ["b.py"]},
                source={"to_seq": 1},
                dedupe_key="iso-cp-b",
            )
            await project_state.append_project_log(
                db,
                workspace_id=workspace.id,
                user_id=owner.id,
                tenant_id=tenant.id,
                session_id=a_hidden.id,
                kind="checkpoint",
                status="applied",
                summary="A hidden checkpoint",
                payload={"changed_files": ["hidden.py"]},
                source={"to_seq": 1},
                dedupe_key="iso-cp-a-hidden",
            )
            await db.commit()
            ids = {
                "tenant": tenant.id,
                "workspace": workspace.id,
                "owner": owner.id,
                "member": member.id,
                "a_main": a_main.id,
                "a_hidden": a_hidden.id,
                "b_main": b_main.id,
                "b_hidden": b_hidden.id,
            }

        async def _load(db):
            tenant_id = ids["tenant"]
            owner = await db.get(User, ids["owner"])
            member = await db.get(User, ids["member"])
            _activate_tenant(owner, tenant_id)
            _activate_tenant(member, tenant_id)
            ws = await db.get(BuildWorkspace, ids["workspace"])
            return owner, member, ws

        # 主会话选择：只返回自己的非隐藏会话，不跟随共享 workspace 上别人的主会话指针。
        async with factory() as db:
            owner, member, ws = await _load(db)
            ws.meta = {**(ws.meta or {}), "pa_primary_session_id": str(ids["b_main"])}
            await db.commit()
            await db.refresh(ws)
            task_svc = PaTaskService(db)
            assert (await task_svc.primary_session_for(ws, owner)).id == ids["a_main"]
            assert (await task_svc.primary_session_for(ws, member)).id == ids["b_main"]
            # 指针指向隐藏会话也要跳过并回退到自己的可见会话
            ws.meta = {**(ws.meta or {}), "pa_primary_session_id": str(ids["a_hidden"])}
            await db.commit()
            await db.refresh(ws)
            assert (await task_svc.primary_session_for(ws, owner)).id == ids["a_main"]

        # 项目详情/列表：sessions/tasks/checkpoints/primary 都按 viewer 隔离且排除隐藏 surface。
        async with factory() as db:
            owner, member, ws = await _load(db)
            svc = PaProjectService(db)
            detail_a = await svc.get_project(owner, str(ws.id))
            detail_b = await svc.get_project(member, str(ws.id))
            assert [s["id"] for s in detail_a["sessions"]] == [str(ids["a_main"])]
            assert [s["id"] for s in detail_b["sessions"]] == [str(ids["b_main"])]
            assert [t["title"] for t in detail_a["tasks"]] == ["A work"]
            assert [t["title"] for t in detail_b["tasks"]] == ["B work"]
            assert [c["summary"] for c in detail_a["checkpoints"]] == ["A checkpoint"]
            assert [c["summary"] for c in detail_b["checkpoints"]] == ["B checkpoint"]
            assert detail_a["primary_session"]["id"] == str(ids["a_main"])
            assert detail_b["primary_session"]["id"] == str(ids["b_main"])
            assert detail_a["project"]["primary_session_id"] == str(ids["a_hidden"])
            listing_a = await svc.list_projects(owner)
            listing_b = await svc.list_projects(member)
            assert listing_a["items"][0]["latest_checkpoint"]["summary"] == "A checkpoint"
            assert listing_b["items"][0]["latest_checkpoint"]["summary"] == "B checkpoint"

            # 针对他人会话/隐藏会话的访问与消息操作被拒绝
            with pytest.raises(HTTPException) as cp_b:
                await svc.list_session_checkpoints(owner, str(ws.id), str(ids["b_main"]))
            assert cp_b.value.status_code == 404
            with pytest.raises(HTTPException) as cp_hidden:
                await svc.list_session_checkpoints(owner, str(ws.id), str(ids["a_hidden"]))
            assert cp_hidden.value.status_code == 404
            with pytest.raises(HTTPException) as primary_hidden:
                await svc.set_primary_session(owner, str(ws.id), str(ids["a_hidden"]))
            assert primary_hidden.value.status_code == 422

            sup = _StubSupervisor()
            with pytest.raises(HTTPException) as msg_other:
                await svc.send_project_message(
                    owner, str(ws.id), text="hi", session_id=str(ids["b_main"]), supervisor=sup
                )
            assert msg_other.value.status_code == 404
            with pytest.raises(HTTPException) as msg_hidden:
                await svc.send_project_message(
                    owner, str(ws.id), text="hi", session_id=str(ids["a_hidden"]), supervisor=sup
                )
            assert msg_hidden.value.status_code == 422
            sent_a = await svc.send_project_message(
                owner, str(ws.id), text="continue A", supervisor=sup
            )
            sent_b = await svc.send_project_message(
                member, str(ws.id), text="continue B", supervisor=sup
            )
            assert sent_a["session_id"] == str(ids["a_main"])
            assert sent_b["session_id"] == str(ids["b_main"])
            assert [item["session_id"] for item in sup.started] == [
                str(ids["a_main"]),
                str(ids["b_main"]),
            ]

        # 移动端投影与派发选项复用同一 viewer-scoped 规则。
        async with factory() as db:
            owner, member, ws = await _load(db)
            ws.meta = {**(ws.meta or {}), "pa_primary_session_id": str(ids["b_main"])}
            await db.commit()
            await db.refresh(ws)
            ctx_owner = MobileContext(user=owner, device=SimpleNamespace(id=1))
            listing = await mobile_projects.list_projects(db, ctx_owner)
            item = next(i for i in listing["items"] if i["id"] == str(ws.id))
            assert item["primary_session"]["id"] == str(ids["a_main"])
            assert item["latest_checkpoint"]["summary"] == "A checkpoint"
            detail = await mobile_projects.get_project(db, ctx_owner, str(ws.id))
            assert [s["id"] for s in detail["sessions"]] == [str(ids["a_main"])]
            assert detail["primary_session"]["id"] == str(ids["a_main"])
            assert [t["title"] for t in detail["tasks"]] == ["A work"]
            options = await mobile_dispatch.get_dispatch_options(db, owner)
            ws_opt = next(w for w in options["workspaces"] if w["id"] == str(ws.id))
            assert ws_opt["primary_session"]["id"] == str(ids["a_main"])
            assert [s["id"] for s in ws_opt["sessions"]] == [str(ids["a_main"])]

    _with_db(monkeypatch, run)
