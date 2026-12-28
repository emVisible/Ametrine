"""移动端受限 API：收件箱/任务投影、注意力回答、任务控制与越权边界。"""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.build import service as build_service_module
from src.config import postgre_addr
from src.mobile import dispatch as mobile_dispatch
from src.mobile import projects as mobile_projects
from src.mobile.auth import MobileContext, hash_mobile_token
from src.mobile.controller import (
    mobile_dispatch_options,
    mobile_inbox,
    mobile_me,
    mobile_memory_recall,
    mobile_respond_attention,
    mobile_task_artifact_content,
    mobile_task_artifacts,
    mobile_task_control,
    mobile_task_create,
    mobile_task_detail,
    mobile_tasks,
)
from src.mobile.dto import MobileProjectMessageIn, MobileTaskCreateIn
from src.pa.delivery import list_presets
from src.models import (
    Artifact,
    Base,
    BuildSession,
    BuildWorkspace,
    MobileDevice,
    PaAttention,
    PaNotification,
    PaTask,
    PluginAudit,
    Role,
    Tenant,
    User,
)
from src.pa.dto import (
    AmyMemoryIn,
    AttentionRespondIn,
    AttentionToolIn,
    TaskControlIn,
    TaskReportIn,
    TaskSpecIn,
)
from src.pa.service import PaTaskService
from src.pa import project_state as pa_project_state
from src.pa.project_service import PaProjectService
from src.personal.service import PersonalService


async def _noop_record(**kwargs):
    return None


def _with_db(monkeypatch, callback):
    monkeypatch.setattr(build_service_module.activity, "record", _noop_record)
    schema = f"test_mobile_api_{uuid.uuid4().hex[:8]}"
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


async def _seed(factory, tmp_path: Path):
    async with factory() as db:
        db.add(Role(id=1, name="user"))
        await db.flush()
        user = User(
            name=f"mapi-{uuid.uuid4().hex[:6]}",
            password="x",
            role_id=1,
            is_active=True,
            token_version=0,
        )
        other = User(
            name=f"mapi-other-{uuid.uuid4().hex[:6]}",
            password="x",
            role_id=1,
            is_active=True,
            token_version=0,
        )
        db.add_all([user, other])
        await db.flush()
        ws = BuildWorkspace(
            user_id=user.id,
            name="Mobile Repo",
            path=str(tmp_path),
            root_path=str(tmp_path),
            slug=f"mobile-{uuid.uuid4().hex[:6]}",
            capabilities={},
            meta={"managed": True},
        )
        db.add(ws)
        await db.commit()
        await db.refresh(user)
        await db.refresh(other)
        await db.refresh(ws)
        token = "amtm_" + uuid.uuid4().hex + uuid.uuid4().hex
        device = MobileDevice(
            user_id=user.id,
            name="Phone",
            token_hash=hash_mobile_token(token),
            token_version=0,
        )
        db.add(device)
        await db.commit()
        await db.refresh(device)
        return SimpleNamespace(
            user=user, other=other, workspace=ws, device=device, token=token
        )


async def _ctx(factory, user_id: int, device_id):
    async with factory() as db:
        user = await db.get(User, user_id)
        device = await db.get(MobileDevice, device_id)
        return MobileContext(user=user, device=device)


def _all_text_keys(value) -> set[str]:
    keys: set[str] = set()
    if isinstance(value, dict):
        for k, v in value.items():
            keys.add(str(k))
            keys |= _all_text_keys(v)
    elif isinstance(value, list):
        for item in value:
            keys |= _all_text_keys(item)
    return keys


def test_mobile_api_projection_attention_control_and_scope(monkeypatch, tmp_path):
    async def run(factory):
        seed = await _seed(factory, tmp_path)
        async with factory() as db:
            user = await db.get(User, seed.user.id)
            service = PaTaskService(db)
            task = await service._create_task(
                user,
                TaskSpecIn(
                    title="Report task",
                    goal="deliver report",
                    project_ref={"project_id": str(seed.workspace.id)},
                    deliverable_preset="report",
                ),
                start=False,
            )
            # 注入敏感字段，验证投影不泄露
            task.context_text = "SECRET_CONTEXT"
            task.context_refs = [
                {
                    "type": "local_file",
                    "root_id": "root-1",
                    "path": "secret.md",
                    "label": "本地文件 secret.md",
                }
            ]
            task.meta = {**(task.meta or {}), "secret_key": "HIDDEN_META"}
            await db.commit()
            attention = await service.create_attention(
                task,
                AttentionToolIn(
                    kind="question",
                    human_action="选择方案 A 还是 B",
                    options=[{"value": "a", "label": "A"}],
                    details={"questions": [{"id": "q1", "question": "选哪个"}]},
                ),
            )
            attention_id = attention["id"]

            queued = await service._create_task(
                user,
                TaskSpecIn(
                    title="Queued task",
                    goal="wait",
                    project_ref={"project_id": str(seed.workspace.id)},
                ),
                start=False,
            )
            queued_id = str(queued.id)

        ctx = await _ctx(factory, seed.user.id, seed.device.id)
        other_ctx = await _ctx(factory, seed.other.id, seed.device.id)
        other_ctx = MobileContext(user=other_ctx.user, device=ctx.device)

        async with factory() as db:
            me = await mobile_me(ctx=ctx)
            assert me["user"]["id"] == seed.user.id
            assert me["device"]["id"] == str(seed.device.id)
            assert "hash" not in json.dumps(me)

            inbox = await mobile_inbox(ctx=ctx, db=db)
            assert [a["id"] for a in inbox["attentions"]] == [attention_id]
            att = inbox["attentions"][0]
            assert att["human_action"] == "选择方案 A 还是 B"
            assert att["task_title"] == "Report task"
            assert att["task_stage"] == "needs_you"
            assert [t["id"] for t in inbox["tasks"]] and "tasks" in inbox
            raw_inbox = json.dumps(inbox, ensure_ascii=False)
            for forbidden in (
                "SECRET_CONTEXT",
                "secret.md",
                "HIDDEN_META",
                str(tmp_path),
                "context_refs",
                "root_path",
                "details",
            ):
                assert forbidden not in raw_inbox, forbidden

            listing = await mobile_tasks(
                stage=None, limit=20, offset=0, ctx=ctx, db=db
            )
            assert listing["total"] == 2 and listing["items"]
            assert set(listing["items"][0]) >= {
                "id",
                "title",
                "stage",
                "allowed_actions",
                "latest_report",
            }
            assert _all_text_keys(listing).isdisjoint(
                {"context_text", "meta", "origin", "project_ref", "context_refs"}
            )

            detail = await mobile_task_detail(
                task_id=str(task.id), ctx=ctx, db=db
            )
            assert detail["id"] == str(task.id)
            assert detail["goal"] == "deliver report"
            assert detail["deliverable_contract"]["preset"] == "report"
            assert detail["allowed_actions"] == ["answer", "stop"]
            forbidden_keys = {
                "context_text",
                "meta",
                "origin",
                "project_ref",
                "context_refs",
                "inputs",
                "reports",
            }
            assert _all_text_keys(detail).isdisjoint(forbidden_keys)
            raw_detail = json.dumps(detail, ensure_ascii=False)
            for forbidden in ("SECRET_CONTEXT", "secret.md", "HIDDEN_META", str(tmp_path)):
                assert forbidden not in raw_detail, forbidden

        # 他人不能读取/回答/控制
        async with factory() as db:
            with pytest.raises(HTTPException) as foreign_detail:
                await mobile_task_detail(
                    task_id=str(task.id), ctx=other_ctx, db=db
                )
            assert foreign_detail.value.status_code == 404
            with pytest.raises(HTTPException) as foreign_respond:
                await mobile_respond_attention(
                    attention_id=attention_id,
                    body=AttentionRespondIn(answer="x"),
                    ctx=other_ctx,
                    db=db,
                    supervisor=SimpleNamespace(),
                )
            assert foreign_respond.value.status_code == 404
            with pytest.raises(HTTPException) as foreign_control:
                await mobile_task_control(
                    task_id=queued_id,
                    body=TaskControlIn(action="stop"),
                    ctx=other_ctx,
                    db=db,
                    supervisor=SimpleNamespace(),
                )
            assert foreign_control.value.status_code == 404

        # 回答注意力：走既有服务，通知撤回
        async with factory() as db:
            answered = await mobile_respond_attention(
                attention_id=attention_id,
                body=AttentionRespondIn(answer="方案 A"),
                ctx=ctx,
                db=db,
                supervisor=SimpleNamespace(),
            )
            assert answered["status"] == "answered"
            assert answered["id"] == attention_id
            row = await db.get(PaAttention, uuid.UUID(attention_id))
            assert row.status == "answered"
            assert row.response == {"answer": "方案 A"}
            notif = (
                await db.execute(
                    select(PaNotification).where(
                        PaNotification.attention_id == row.id
                    )
                )
            ).scalar_one()
            assert notif.status == "withdrawn"

        # 非法阶段动作 409
        async with factory() as db:
            with pytest.raises(HTTPException) as not_allowed:
                await mobile_task_control(
                    task_id=queued_id,
                    body=TaskControlIn(action="continue"),
                    ctx=ctx,
                    db=db,
                    supervisor=SimpleNamespace(),
                )
            assert not_allowed.value.status_code == 409

        # done：preflight 未通过 409；显式忽略原因才放行并留痕
        async with factory() as db:
            service = PaTaskService(db)
            task_row = await db.get(PaTask, task.id)
            await service.submit_report(
                task_row,
                TaskReportIn(state="ready", summary="done", evidence={}),
                source="worker",
            )
        async with factory() as db:
            detail = await mobile_task_detail(
                task_id=str(task.id), ctx=ctx, db=db
            )
            assert detail["stage"] == "review_ready"
            assert detail["latest_report"]["state"] == "ready"
            assert "done" in detail["allowed_actions"]
            assert detail["preflight"]["ok"] is False
            assert any(
                item["code"] == "missing_artifacts"
                for item in detail["preflight"]["findings"]
            )
            with pytest.raises(HTTPException) as blocked:
                await mobile_task_control(
                    task_id=str(task.id),
                    body=TaskControlIn(action="done"),
                    ctx=ctx,
                    db=db,
                    supervisor=SimpleNamespace(),
                )
            assert blocked.value.status_code == 409
            assert "交付前检查未通过" in blocked.value.detail

            done = await mobile_task_control(
                task_id=str(task.id),
                body=TaskControlIn(
                    action="done",
                    meta={"preflight_override_reason": "先交付，报告后补"},
                ),
                ctx=ctx,
                db=db,
                supervisor=SimpleNamespace(),
            )
            assert done["stage"] == "done"
            row = await db.get(PaTask, task.id)
            assert (row.meta or {}).get("preflight_waived", {}).get("reason") == (
                "先交付，报告后补"
            )
            audits = (
                await db.execute(
                    select(PluginAudit).where(
                        PluginAudit.profile == "pa-delivery",
                        PluginAudit.action == "preflight_waive",
                        PluginAudit.target == str(task.id),
                    )
                )
            ).scalars().all()
            assert len(audits) == 1

    _with_db(monkeypatch, run)


def test_mobile_build_bound_attention_routes_supervisor(monkeypatch, tmp_path):
    class FakeSupervisor:
        def __init__(self):
            self.responded: list[tuple] = []

        async def respond_interaction(self, user, session_id, interaction_id, response):
            self.responded.append((user.id, session_id, interaction_id, response))
            return {"ok": True, "response": response}

    async def run(factory):
        seed = await _seed(factory, tmp_path)
        async with factory() as db:
            user = await db.get(User, seed.user.id)
            service = PaTaskService(db)
            task = await service._create_task(
                user,
                TaskSpecIn(
                    title="Build-bound",
                    goal="approve",
                    project_ref={"project_id": str(seed.workspace.id)},
                ),
                start=False,
            )
            session = BuildSession(
                workspace_id=seed.workspace.id,
                user_id=user.id,
                title="Build session",
                kind="build",
                status="waiting",
            )
            db.add(session)
            await db.flush()
            session.task_id = task.id
            task.build_session_id = session.id
            await db.commit()
            attention = await service.create_attention(
                task,
                AttentionToolIn(
                    kind="question",
                    human_action="模型有一个问题",
                    reply_to="interaction-1",
                    details={"questions": [{"id": "q1", "question": "继续吗"}]},
                ),
            )
            attention_id = attention["id"]
            session_id = str(session.id)

        ctx = await _ctx(factory, seed.user.id, seed.device.id)
        supervisor = FakeSupervisor()
        async with factory() as db:
            answered = await mobile_respond_attention(
                attention_id=attention_id,
                body=AttentionRespondIn(answer="继续"),
                ctx=ctx,
                db=db,
                supervisor=supervisor,
            )
            assert answered["status"] == "answered"
        assert len(supervisor.responded) == 1
        uid, sid, reply_to, response = supervisor.responded[0]
        assert uid == seed.user.id
        assert sid == session_id and reply_to == "interaction-1"
        assert response == {
            "answers": [{"id": "q1", "selected": [], "custom": "继续"}]
        }
        async with factory() as db:
            row = await db.get(PaAttention, uuid.UUID(attention_id))
            assert row.status == "answered"

    _with_db(monkeypatch, run)


class _DispatchSupervisor:
    def __init__(self):
        self.started: list[dict] = []

    async def start_turn(self, user, session_id, prompt, attachments=None, *, mode="queue", **kwargs):
        self.started.append(
            {
                "user_id": user.id,
                "session_id": session_id,
                "prompt": prompt,
                "mode": mode,
                "context_refs": kwargs.get("context_refs"),
                "context_text": kwargs.get("context_text", ""),
            }
        )
        return {"run_id": str(uuid.uuid4()), "session_id": session_id}


def test_mobile_dispatch_options_workspaces_presets_and_scope(monkeypatch, tmp_path):
    async def run(factory):
        seed = await _seed(factory, tmp_path)
        now = datetime.now(timezone.utc)
        async with factory() as db:
            user = await db.get(User, seed.user.id)
            other = await db.get(User, seed.other.id)
            newer = BuildWorkspace(
                user_id=user.id,
                name="Newer Project",
                path=str(tmp_path / "newer"),
                root_path=str(tmp_path / "newer"),
                slug="newer-project",
                capabilities={},
                meta={"managed": True},
                updated_at=now + timedelta(seconds=2),
                created_at=now + timedelta(seconds=1),
            )
            worktree = BuildWorkspace(
                user_id=user.id,
                name="Internal Worktree",
                path=str(tmp_path / "worktree"),
                root_path=str(tmp_path / "worktree"),
                slug="worktree-project",
                capabilities={},
                meta={"worktree_of": str(seed.workspace.id)},
                updated_at=now + timedelta(seconds=10),
            )
            other_ws = BuildWorkspace(
                user_id=other.id,
                name="Other Private",
                path=str(tmp_path / "other"),
                root_path=str(tmp_path / "other"),
                slug="other-private",
                capabilities={},
                meta={"managed": True},
            )
            db.add_all([newer, worktree, other_ws])
            await db.commit()
            newer_id = str(newer.id)
            other = await db.get(User, seed.other.id)

        ctx = await _ctx(factory, seed.user.id, seed.device.id)
        other_ctx = MobileContext(user=other, device=ctx.device)
        async with factory() as db:
            options = await mobile_dispatch_options(ctx=ctx, db=db)
            assert [w["name"] for w in options["workspaces"]] == [
                "Newer Project",
                "Mobile Repo",
            ]
            assert options["default_workspace_id"] == newer_id
            assert options["default_preset"] == "standard"
            assert options["presets"] == list_presets()
            assert all({"id", "name"} <= set(w) for w in options["workspaces"])
            assert all(
                set(w) == {"id", "name", "primary_session", "sessions"}
                for w in options["workspaces"]
            )
            raw = json.dumps(options, ensure_ascii=False)
            assert str(tmp_path) not in raw
            assert "root_path" not in raw and "worktree" not in raw.lower()

            other_options = await mobile_dispatch_options(ctx=other_ctx, db=db)
            assert [w["name"] for w in other_options["workspaces"]] == [
                "Other Private"
            ]

        # 桌面 JWT 没有 amtm_ 前缀，被设备令牌鉴权直接拒绝（同一端点复用现有依赖）。
        from src.mobile.auth import get_mobile_context

        with pytest.raises(HTTPException) as bad_token:
            await get_mobile_context(
                token="eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.x", db=None  # type: ignore[arg-type]
            )
        assert bad_token.value.status_code == 401

    _with_db(monkeypatch, run)


def test_mobile_task_create_defaults_audit_and_idempotency(monkeypatch, tmp_path):
    async def run(factory):
        seed = await _seed(factory, tmp_path)
        ctx = await _ctx(factory, seed.user.id, seed.device.id)
        supervisor = _DispatchSupervisor()
        body = MobileTaskCreateIn(
            goal="  帮我调研 X\n输出报告  ",
            request_id="req-mobile-0001",
            deliverable_preset="report",
            approval_policy="strict",
        )
        async with factory() as db:
            created = await mobile_task_create(
                body=body, ctx=ctx, db=db, supervisor=supervisor
            )
        assert created["goal"] == "帮我调研 X\n输出报告"
        assert created["title"] == "帮我调研 X"
        assert created["acceptance"] == ["完成用户目标并回报结果", "说明验证方式与产出"]
        assert created["deliverable_preset"] == "report"
        assert created["deliverable_contract"]["preset"] == "report"
        assert created["stage"] == "working"
        assert set(created).isdisjoint(
            {"context_refs", "origin", "project_ref", "meta", "context_text"}
        )
        task_id = created["id"]
        assert len(supervisor.started) == 1
        assert supervisor.started[0]["context_refs"] is None

        async with factory() as db:
            row = await db.get(PaTask, uuid.UUID(task_id))
            assert row.origin == {
                "source": "mobile",
                "device_id": str(seed.device.id),
                "request_id": "req-mobile-0001",
            }
            assert row.capability_profile == "full"
            assert row.model_binding == "build"
            assert row.approval_policy == "strict"
            assert row.context_refs == []
            assert row.network is None
            assert row.acceptance == ["完成用户目标并回报结果", "说明验证方式与产出"]
            audits = (
                await db.execute(
                    select(PluginAudit).where(
                        PluginAudit.profile == "mobile-dispatch",
                        PluginAudit.action == "task_dispatch",
                    )
                )
            ).scalars().all()
            assert len(audits) == 1
            assert audits[0].target == task_id
            detail = audits[0].detail
            assert detail["device_id"] == str(seed.device.id)
            assert detail["goal_chars"] == len("帮我调研 X\n输出报告")
            assert detail["request_id"] == "req-mobile-0001"
            assert detail["deliverable_preset"] == "report"
            assert detail["approval_policy"] == "strict"
            assert "帮我调研" not in json.dumps(detail, ensure_ascii=False)
            assert "输出报告" not in json.dumps(detail, ensure_ascii=False)

        # 同设备同 request_id 重试：返回同一任务，不再启动 run、不再写审计、不增任务。
        async with factory() as db:
            again = await mobile_task_create(
                body=body, ctx=ctx, db=db, supervisor=supervisor
            )
        assert again["id"] == task_id
        assert len(supervisor.started) == 1
        async with factory() as db:
            tasks = (
                await db.execute(
                    select(PaTask).where(PaTask.user_id == seed.user.id)
                )
            ).scalars().all()
            assert len(tasks) == 1
            audits = (
                await db.execute(
                    select(PluginAudit).where(
                        PluginAudit.profile == "mobile-dispatch"
                    )
                )
            ).scalars().all()
            assert len(audits) == 1

        # 不同 request_id 正常新建。
        async with factory() as db:
            second = await mobile_task_create(
                body=MobileTaskCreateIn(
                    goal="第二个任务",
                    request_id="req-mobile-0002",
                    project_id=str(seed.workspace.id),
                ),
                ctx=ctx,
                db=db,
                supervisor=supervisor,
            )
        assert second["id"] != task_id
        assert second["deliverable_preset"] == "standard"
        async with factory() as db:
            second_row = await db.get(PaTask, uuid.UUID(second["id"]))
            assert second_row.approval_policy == "standard"

    _with_db(monkeypatch, run)


def test_mobile_memory_recall_and_task_create_with_memory_refs(monkeypatch, tmp_path):
    for bad in (
        ["not-an-event"],
        ["ev-00001"],
        ["ev-000001; drop"],
        ["ev-000001", "ev-000002", "ev-000003", "ev-000004", "ev-000005", "ev-000006", "ev-000007"],
    ):
        with pytest.raises(ValidationError):
            MobileTaskCreateIn(
                goal="x", request_id="req-mem-bad-1", memory_event_ids=bad
            )
    assert MobileTaskCreateIn(
        goal="x",
        request_id="req-mem-dedupe",
        memory_event_ids=["ev-000001", " ev-000001 "],
    ).memory_event_ids == ["ev-000001"]

    async def run(factory):
        seed = await _seed(factory, tmp_path)
        async with factory() as db:
            user = await db.get(User, seed.user.id)
            tenant = Tenant(name=f"mobile-mem-{uuid.uuid4().hex[:6]}", mode="personal")
            db.add(tenant)
            await db.flush()
            user.personal_tenant_id = tenant.id
            await db.commit()
            await db.refresh(user)
            written = await PaTaskService(db).amy_memory_write(
                user,
                AmyMemoryIn(text="记住我喜欢 pytest", why="user said keep", confirm=True),
            )
            event_id = written["event"]["id"]

        ctx = await _ctx(factory, seed.user.id, seed.device.id)
        supervisor = _DispatchSupervisor()
        async with factory() as db:
            recalled = await mobile_memory_recall(
                q="按我喜欢的方式跑 pytest", limit=5, ctx=ctx, db=db
            )
            assert recalled["count"] == 1
            assert recalled["items"][0]["event_id"] == event_id
            assert recalled["items"][0]["phase"] == "stable"
            assert "text" not in recalled["items"][0]

            created = await mobile_task_create(
                body=MobileTaskCreateIn(
                    goal="按我喜欢的方式跑 pytest",
                    request_id="req-mobile-mem-1",
                    memory_event_ids=[event_id],
                ),
                ctx=ctx,
                db=db,
                supervisor=supervisor,
            )
            assert created["stage"] == "working"
            assert "memory_snapshot" not in created
            task_id = created["id"]

            # 不存在的 event id 在解析引用时拒绝，不留下第二条任务或审计。
            with pytest.raises(HTTPException) as missing:
                await mobile_task_create(
                    body=MobileTaskCreateIn(
                        goal="按不存在的记忆做",
                        request_id="req-mobile-mem-2",
                        memory_event_ids=["ev-999999"],
                    ),
                    ctx=ctx,
                    db=db,
                    supervisor=_DispatchSupervisor(),
                )
            assert missing.value.status_code == 404

        assert "记住我喜欢 pytest" in supervisor.started[0]["context_text"]
        async with factory() as db:
            tasks = (
                await db.execute(
                    select(PaTask).where(PaTask.user_id == seed.user.id)
                )
            ).scalars().all()
            assert [str(row.id) for row in tasks] == [task_id]
            row = tasks[0]
            assert [ref["event_id"] for ref in row.context_refs] == [event_id]
            assert row.context_refs[0]["type"] == "personal_quote"
            snapshot = row.meta["memory_snapshot"]
            assert snapshot[0]["event_id"] == event_id
            assert "pytest" in snapshot[0]["excerpt"]
            audits = (
                await db.execute(
                    select(PluginAudit).where(
                        PluginAudit.profile == "mobile-dispatch",
                        PluginAudit.action == "task_dispatch",
                    )
                )
            ).scalars().all()
            assert len(audits) == 1
            assert audits[0].detail["memory_refs"] == 1
            assert "pytest" not in json.dumps(audits[0].detail, ensure_ascii=False)

    _with_db(monkeypatch, run)


def test_mobile_task_artifacts_list_and_text_preview(monkeypatch, tmp_path):
    async def run(factory):
        seed = await _seed(factory, tmp_path)
        ctx = await _ctx(factory, seed.user.id, seed.device.id)
        other = await _ctx(factory, seed.other.id, seed.device.id)
        (tmp_path / "report.md").write_text("# 交付报告\n\n全部通过\n", encoding="utf-8")
        (tmp_path / "blob.bin").write_bytes(b"\x00\x01\x02binary")
        supervisor = _DispatchSupervisor()
        async with factory() as db:
            created = await mobile_task_create(
                body=MobileTaskCreateIn(
                    goal="写一份交付报告",
                    request_id="req-artifacts-1",
                    deliverable_preset="report",
                ),
                ctx=ctx,
                db=db,
                supervisor=supervisor,
            )
            task_id = created["id"]
            row = await db.get(PaTask, uuid.UUID(task_id))
            report = Artifact(
                session_id=row.build_session_id,
                workspace_id=seed.workspace.id,
                user_id=seed.user.id,
                path="report.md",
                title="交付报告",
                kind="doc",
                size=len("# 交付报告\n\n全部通过\n".encode()),
                sha256="a" * 64,
            )
            blob = Artifact(
                session_id=row.build_session_id,
                workspace_id=seed.workspace.id,
                user_id=seed.user.id,
                path="blob.bin",
                title="",
                kind="file",
                size=10,
                sha256="b" * 64,
            )
            db.add_all([report, blob])
            await db.commit()
            report_id, blob_id = str(report.id), str(blob.id)

        async with factory() as db:
            listed = await mobile_task_artifacts(task_id=task_id, ctx=ctx, db=db)
            assert listed["count"] == 2
            by_id = {item["id"]: item for item in listed["items"]}
            assert by_id[report_id]["title"] == "交付报告"
            assert by_id[report_id]["previewable"] is True
            assert by_id[report_id]["path"] == "report.md"
            assert by_id[blob_id]["previewable"] is False
            assert by_id[blob_id]["title"] == "blob.bin"
            raw = json.dumps(listed, ensure_ascii=False)
            assert str(tmp_path) not in raw
            assert "sha256" not in raw and "a" * 64 not in raw

            content = await mobile_task_artifact_content(
                task_id=task_id, artifact_id=report_id, ctx=ctx, db=db
            )
            assert content["binary"] is False
            assert "全部通过" in content["content"]
            assert content["truncated"] is False

            binary = await mobile_task_artifact_content(
                task_id=task_id, artifact_id=blob_id, ctx=ctx, db=db
            )
            assert binary["binary"] is True
            assert binary["content"] is None

            with pytest.raises(HTTPException) as missing:
                await mobile_task_artifact_content(
                    task_id=task_id, artifact_id=str(uuid.uuid4()), ctx=ctx, db=db
                )
            assert missing.value.status_code == 404
            with pytest.raises(HTTPException) as foreign:
                await mobile_task_artifacts(task_id=task_id, ctx=other, db=db)
            assert foreign.value.status_code == 404
            with pytest.raises(HTTPException) as bad_id:
                await mobile_task_artifact_content(
                    task_id=task_id, artifact_id="not-a-uuid", ctx=ctx, db=db
                )
            assert bad_id.value.status_code == 404

    _with_db(monkeypatch, run)


def test_mobile_task_create_rejects_extra_fields_and_foreign_project(monkeypatch, tmp_path):
    for extra in (
        {"network": {"mode": "full", "hosts": []}},
        {"context_refs": [{"type": "kb_document", "document_id": "x"}]},
        {"capability_profile": "restricted"},
        {"budget": {"max_tokens": 1}},
        {"model_binding": "other"},
    ):
        with pytest.raises(ValidationError):
            MobileTaskCreateIn(goal="x", request_id="req-extra-0001", **extra)

    async def run(factory):
        seed = await _seed(factory, tmp_path)
        ctx = await _ctx(factory, seed.user.id, seed.device.id)
        async with factory() as db:
            other = await db.get(User, seed.other.id)
            foreign = BuildWorkspace(
                user_id=other.id,
                name="Foreign",
                path=str(tmp_path / "foreign"),
                root_path=str(tmp_path / "foreign"),
                slug="foreign",
                capabilities={},
                meta={"managed": True},
            )
            db.add(foreign)
            await db.commit()
            foreign_id = str(foreign.id)

        async with factory() as db:
            with pytest.raises(HTTPException) as denied:
                await mobile_task_create(
                    body=MobileTaskCreateIn(
                        goal="越权派发",
                        request_id="req-foreign-0001",
                        project_id=foreign_id,
                    ),
                    ctx=ctx,
                    db=db,
                    supervisor=_DispatchSupervisor(),
                )
            assert denied.value.status_code == 404
            # 失败请求不留下任务或审计。
            assert (
                await db.execute(
                    select(PaTask).where(PaTask.user_id == seed.user.id)
                )
            ).scalars().all() == []
            assert (
                await db.execute(
                    select(PluginAudit).where(
                        PluginAudit.profile == "mobile-dispatch"
                    )
                )
            ).scalars().all() == []

    _with_db(monkeypatch, run)


def test_mobile_task_create_rate_limits_and_concurrent_duplicate(monkeypatch, tmp_path):
    async def run(factory):
        seed = await _seed(factory, tmp_path)
        ctx = await _ctx(factory, seed.user.id, seed.device.id)
        supervisor = _DispatchSupervisor()
        monkeypatch.setattr(mobile_dispatch, "DEVICE_MAX_TASKS", 1)
        body = MobileTaskCreateIn(
            goal="限流任务",
            request_id="req-limit-0001",
            project_id=str(seed.workspace.id),
        )
        async with factory() as db:
            first = await mobile_task_create(
                body=body, ctx=ctx, db=db, supervisor=supervisor
            )
            # 同 request_id 重试仍返回已有任务，不消耗额外限额。
            retry = await mobile_task_create(
                body=body, ctx=ctx, db=db, supervisor=supervisor
            )
            assert retry["id"] == first["id"]
            with pytest.raises(HTTPException) as device_limit:
                await mobile_task_create(
                    body=MobileTaskCreateIn(
                        goal="第二个任务",
                        request_id="req-limit-0002",
                        project_id=str(seed.workspace.id),
                    ),
                    ctx=ctx,
                    db=db,
                    supervisor=supervisor,
                )
            assert device_limit.value.status_code == 429
            assert "频繁" in device_limit.value.detail or "上限" in device_limit.value.detail

        # 用户级 24h 限额（设备限额放宽后仍被用户限额拦截）。
        monkeypatch.setattr(mobile_dispatch, "DEVICE_MAX_TASKS", 10)
        monkeypatch.setattr(mobile_dispatch, "USER_MAX_TASKS", 1)
        async with factory() as db:
            with pytest.raises(HTTPException) as user_limit:
                await mobile_task_create(
                    body=MobileTaskCreateIn(
                        goal="用户限额外的任务",
                        request_id="req-limit-0003",
                        project_id=str(seed.workspace.id),
                    ),
                    ctx=ctx,
                    db=db,
                    supervisor=supervisor,
                )
            assert user_limit.value.status_code == 429
            assert "24 小时" in user_limit.value.detail

    _with_db(monkeypatch, run)

    async def concurrent(factory):
        seed = await _seed(factory, tmp_path)
        supervisor = _DispatchSupervisor()
        body = MobileTaskCreateIn(
            goal="并发派发同一个任务",
            request_id="req-concurrent-0001",
            project_id=str(seed.workspace.id),
        )

        async def invoke():
            async with factory() as db:
                ctx = MobileContext(
                    user=await db.get(User, seed.user.id),
                    device=await db.get(MobileDevice, seed.device.id),
                )
                return await mobile_task_create(
                    body=body, ctx=ctx, db=db, supervisor=supervisor
                )

        results = await asyncio.gather(invoke(), invoke())
        assert results[0]["id"] == results[1]["id"]
        assert len(supervisor.started) == 1
        async with factory() as db:
            rows = (
                await db.execute(
                    select(PaTask).where(PaTask.user_id == seed.user.id)
                )
            ).scalars().all()
            assert len(rows) == 1

    _with_db(monkeypatch, concurrent)


def test_mobile_memory_review_endpoints(monkeypatch, tmp_path):
    from src.mobile import memory as mobile_memory
    from src.mobile.controller import (
        mobile_memory_companions,
        mobile_memory_digest,
        mobile_memory_items,
        mobile_memory_remember,
        mobile_memory_timeline,
        mobile_memory_conflicts,
        mobile_memory_resolve_conflict,
        mobile_memory_feedback,
        mobile_memory_withhold,
        mobile_memory_restore_withheld,
        mobile_memory_forget,
        mobile_memory_accept_candidate,
        mobile_memory_reject_candidate,
    )
    from src.models import PersonalMemoryItem, PersonalCompanion
    from src.personal.companions import create_companion
    from src.personal.projection import MemoryProjection

    async def run(factory):
        seed = await _seed(factory, tmp_path)
        async with factory() as db:
            user = await db.get(User, seed.user.id)
            tenant = Tenant(name=f"mobile-mem-{uuid.uuid4().hex[:6]}", mode="personal")
            db.add(tenant)
            await db.flush()
            user.personal_tenant_id = tenant.id
            await db.commit()
            await create_companion(db, tenant.id, name="Lin", color="sky")

        ctx = await _ctx(factory, seed.user.id, seed.device.id)
        async with factory() as db:
            comps = await mobile_memory_companions(ctx=ctx, db=db)
            assert [c["id"] for c in comps["items"]] == ["amy", "lin"]

            added = await mobile_memory_remember(
                body=mobile_memory.MobileRememberIn(
                    text="第一次和 Lin 去海边", companion="lin"
                ),
                ctx=ctx, db=db,
            )
            item = added["item"]
            assert item["space"] == "relationship:lin"
            digest = await mobile_memory_digest(companion="lin", ctx=ctx, db=db)
            assert any(i["id"] == item["id"] for i in digest["items"])
            digest_amy = await mobile_memory_digest(companion="amy", ctx=ctx, db=db)
            assert all(i["id"] != item["id"] for i in digest_amy["items"])
            tl = await mobile_memory_timeline(companion="lin", limit=50, ctx=ctx, db=db)
            assert tl["total"] >= 1 and all(i["space"] == "relationship:lin" for i in tl["items"])
            listed = await mobile_memory_items(
                status="active", space="relationship:lin", memory_type=None,
                q="", limit=50, offset=0, ctx=ctx, db=db,
            )
            assert listed["total"] >= 1

            fb = await mobile_memory_feedback(
                item_id=item["id"],
                body=mobile_memory.MobileFeedbackIn(signal="helpful", note="ok"),
                ctx=ctx, db=db,
            )
            assert fb["ok"] is True
            withheld = await mobile_memory_withhold(item_id=item["id"], ctx=ctx, db=db)
            assert withheld["item"]["status"] == "withheld"
            restored = await mobile_memory_restore_withheld(item_id=item["id"], ctx=ctx, db=db)
            assert restored["item"]["status"] == "active"

            # Candidate accept/reject and conflict resolve flow.
            projection = MemoryProjection(db)
            tenant_id = await PersonalService(db).tenant_id(await db.get(User, seed.user.id))
            cand1 = await projection.create_item(
                tenant_id, actor="me", memory_type="preference", space="user_core",
                text="喜欢喝乌龙茶", evidence=[{"source_kind": "message", "source_id": "c1", "quote": "乌龙茶"}],
                status="candidate", review_status="pending", origin="inferred",
                auto_accept_hours=None,
            )
            accepted = await mobile_memory_accept_candidate(
                item_id=cand1.id, body=None, ctx=ctx, db=db
            )
            assert accepted["item"]["status"] == "active"
            cand2 = await projection.create_item(
                tenant_id, actor="me", memory_type="preference", space="user_core",
                text="想喝咖啡", evidence=[{"source_kind": "message", "source_id": "c2", "quote": "咖啡"}],
                status="candidate", review_status="pending", origin="inferred",
                auto_accept_hours=None,
            )
            rejected = await mobile_memory_reject_candidate(item_id=cand2.id, ctx=ctx, db=db)
            assert rejected["item"]["status"] == "rejected"
            # Contested item resolve via mobile.
            item_a = await projection.remember(
                tenant_id, actor="me", text="住在北京", memory_type="profile",
                entity_key="user.location",
                evidence=[{"source_kind": "message", "source_id": "l1", "quote": "北京"}],
            )
            item_b = await projection.remember(
                tenant_id, actor="me", text="住在上海", memory_type="profile",
                entity_key="user.location",
                evidence=[{"source_kind": "message", "source_id": "l2", "quote": "上海"}],
            )
            await projection.mark_contested(
                tenant_id, item_b.id, actor="me", conflict_group=item_b.id
            )
            conflicts = await mobile_memory_conflicts(ctx=ctx, db=db)
            assert conflicts["conflicts"]
            resolved = await mobile_memory_resolve_conflict(
                conflict_id=conflicts["conflicts"][0]["id"],
                body=mobile_memory.MobileConflictResolveIn(action="keep_new", note="mobile"),
                ctx=ctx, db=db,
            )
            assert resolved["ok"] is True

            forgotten = await mobile_memory_forget(
                item_id=item["id"], reason="test", ctx=ctx, db=db
            )
            assert forgotten["item"]["status"] == "retracted"

    _with_db(monkeypatch, run)


class _ProjectMessageSupervisor:
    def __init__(self):
        self.started = []

    async def start_turn(self, user, session_id, prompt, attachments=None, *, mode="queue", **kwargs):
        self.started.append(
            {"session_id": str(session_id), "prompt": prompt, "mode": mode}
        )
        return {"run_id": str(uuid.uuid4()), "session_id": str(session_id), "queued": False}


def test_mobile_project_views_message_and_dispatch_targets(monkeypatch, tmp_path):
    async def run(factory):
        seed = await _seed(factory, tmp_path)
        async with factory() as db:
            main = BuildSession(
                workspace_id=seed.workspace.id,
                user_id=seed.user.id,
                title="主会话",
                kind="build",
                status="idle",
            )
            extra = BuildSession(
                workspace_id=seed.workspace.id,
                user_id=seed.user.id,
                title="旁支会话",
                kind="build",
                status="idle",
            )
            creator = BuildSession(
                workspace_id=seed.workspace.id,
                user_id=seed.user.id,
                title="creator",
                kind="creator",
                status="idle",
            )
            db.add_all([main, extra, creator])
            await db.commit()
            await db.refresh(main)
            await db.refresh(extra)
            svc = PaProjectService(db)
            await svc.add_entry(
                seed.user, str(seed.workspace.id), kind="decision", text="使用 cookie 会话"
            )
            await svc.add_entry(
                seed.user, str(seed.workspace.id), kind="next_step", text="补充过期会话测试"
            )
            await svc.add_entry(
                seed.user, str(seed.workspace.id), kind="open_loop", text="部署脚本还没更新"
            )
            await pa_project_state.append_project_log(
                db,
                workspace_id=seed.workspace.id,
                user_id=seed.user.id,
                session_id=main.id,
                kind="checkpoint",
                status="applied",
                summary="完成登录修复并跑通测试",
                payload={"changed_files": ["login.py"], "tests": [{"command": "pytest -q", "status": "passed"}]},
                source={"from_seq": 0, "to_seq": 2},
                dedupe_key="mobile-cp-1",
            )
            main_id = str(main.id)
            extra_id = str(extra.id)

        ctx = await _ctx(factory, seed.user.id, seed.device.id)
        other_ctx = MobileContext(user=seed.other, device=ctx.device)
        async with factory() as db:
            listing = await mobile_projects.list_projects(db, ctx)
            assert listing["total"] == 1
            item = listing["items"][0]
            assert item["name"] == "Mobile Repo"
            assert item["focus"] == "" and item["confirmed"]["open_loops"] == 1
            assert item["next_steps"][0]["text"] == "补充过期会话测试"
            assert item["primary_session"]["id"] == main_id
            assert item["latest_checkpoint"]["summary"] == "完成登录修复并跑通测试"
            blob = json.dumps(listing, ensure_ascii=False)
            for forbidden in ("root_path", "str(tmp_path)", "meta", "context_text", "slug"):
                assert forbidden not in blob
            detail = await mobile_projects.get_project(db, ctx, str(seed.workspace.id))
            assert detail["project"]["name"] == "Mobile Repo"
            assert detail["state"]["decisions"][0]["text"] == "使用 cookie 会话"
            assert detail["state"]["next_steps"][0]["text"] == "补充过期会话测试"
            assert {s["id"] for s in detail["sessions"]} == {extra_id, main_id}
            assert all(s["title"] != "creator" for s in detail["sessions"])
            assert detail["sync"]["latest_checkpoint_id"] is not None
            detail_blob = json.dumps(detail, ensure_ascii=False)
            for forbidden in ("root_path", "str(tmp_path)", "context_text", "slug", "meta"):
                assert forbidden not in detail_blob
            page = await mobile_projects.list_checkpoints(
                db, ctx, str(seed.workspace.id), main_id, limit=10, offset=0
            )
            assert page["items"][0]["summary"] == "完成登录修复并跑通测试"
            assert page["items"][0]["changed_files"] == ["login.py"]
            assert page["has_more"] is False
            # 跨用户 404
            with pytest.raises(HTTPException) as cross:
                await mobile_projects.get_project(db, other_ctx, str(seed.workspace.id))
            assert cross.value.status_code == 404
            with pytest.raises(HTTPException) as cross_cp:
                await mobile_projects.list_checkpoints(
                    db, other_ctx, str(seed.workspace.id), main_id
                )
            assert cross_cp.value.status_code == 404
            # 主会话消息（默认主会话）
            sup = _ProjectMessageSupervisor()
            sent = await mobile_projects.send_main_message(
                db,
                ctx,
                str(seed.workspace.id),
                MobileProjectMessageIn(text="继续检查登录流程"),
                supervisor=sup,
            )
            assert sent["session_id"] == main_id
            assert sup.started[-1]["session_id"] == main_id
            assert sup.started[-1]["prompt"] == "继续检查登录流程"
            audits = (
                await db.execute(
                    select(PluginAudit).where(PluginAudit.profile == "mobile-project")
                )
            ).scalars().all()
            assert len(audits) == 1 and audits[0].action == "main_message"
            assert "继续检查登录流程" not in json.dumps(audits[0].detail, ensure_ascii=False)
            with pytest.raises(HTTPException) as cross_msg:
                await mobile_projects.send_main_message(
                    db,
                    other_ctx,
                    str(seed.workspace.id),
                    MobileProjectMessageIn(text="越界"),
                    supervisor=sup,
                )
            assert cross_msg.value.status_code == 404

        # dispatch-options 添加会话摘要，现有字段兼容
        async with factory() as db:
            options = await mobile_dispatch.get_dispatch_options(db, seed.user)
            ws_opt = options["workspaces"][0]
            assert ws_opt["primary_session"]["id"] == main_id
            assert {s["id"] for s in ws_opt["sessions"]} == {extra_id, main_id}
            assert options["default_workspace_id"] == str(seed.workspace.id)
            assert options["default_preset"] == "standard"
            # existing_session 复用已有会话，不新建 BuildSession
            sup = _ProjectMessageSupervisor()
            created = await mobile_dispatch.create_mobile_task(
                db,
                ctx,
                MobileTaskCreateIn(
                    goal="继续主会话工作",
                    request_id="req-mobile-target-0001",
                    project_id=str(seed.workspace.id),
                    dispatch_mode="existing_session",
                    session_id=main_id,
                ),
                supervisor=sup,
            )
            assert created["id"]
            assert sup.started[-1]["session_id"] == main_id
            task_row = await db.get(PaTask, uuid.UUID(created["id"]))
            assert str(task_row.session_id) == main_id

    _with_db(monkeypatch, run)
