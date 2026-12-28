"""M2/M3：项目状态 brief 回注、dsh 项目工具、Amy 项目问答、派发目标与多任务路由。"""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from starlette.requests import Request

from src.build import controller as build_controller
from src.build import gateway
from src.build import service as build_service_module
from src.build.dsh import EngineSupervisor
from src.config import postgre_addr
from src.models import (
    Base,
    BuildSession,
    BuildWorkspace,
    PaProjectLog,
    PaProjectState,
    PaTask,
    PaTaskEvent,
    Role,
    User,
)
from src.pa import bridge as pa_bridge
from src.pa import project_context, project_state, worktree
from src.pa.controller import pa_tool_task_report
from src.pa.dto import TaskControlIn, TaskReportIn, TaskSpecIn
from src.pa.project_service import PaProjectService, amy_project_context
from src.pa.service import PaTaskService


async def _noop_record(**kwargs):
    return None


def _with_db(monkeypatch, callback):
    monkeypatch.setattr(build_service_module.activity, "record", _noop_record)
    schema = f"test_pa_fusion_{uuid.uuid4().hex[:8]}"
    base = make_url(postgre_addr)
    admin = create_async_engine(base, poolclass=None)
    engine = create_async_engine(
        base,
        connect_args={"server_settings": {"search_path": f"{schema},public"}},
    )
    factory = async_sessionmaker(engine, expire_on_commit=False)

    class _Ctx:
        def __init__(self, session_factory):
            self.session = session_factory()

        async def __aenter__(self):
            return await self.session.__aenter__()

        async def __aexit__(self, *args):
            return await self.session.__aexit__(*args)

    monkeypatch.setattr(pa_bridge, "async_session", lambda: _Ctx(factory))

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


class FakeSupervisor:
    def __init__(self):
        self.started = []

    async def start_turn(self, user, session_id, prompt, attachments=None, *, mode="queue", **kwargs):
        self.started.append(
            {"session_id": str(session_id), "prompt": prompt, "mode": mode, **kwargs}
        )
        return {"run_id": str(uuid.uuid4()), "session_id": str(session_id), "queued": False}

    async def continue_session(self, user, session_id):
        return {"run_id": str(uuid.uuid4()), "session_id": str(session_id)}

    async def cancel_session(self, user, session_id):
        return {"ok": True}


async def _seed(factory, tmp_path: Path, *, name="PA Repo", slug=None):
    async with factory() as db:
        role = Role(name=f"user-{uuid.uuid4().hex[:8]}")
        db.add(role)
        await db.flush()
        user = User(
            name=f"pa-{uuid.uuid4().hex[:6]}",
            password="x",
            role_id=role.id,
            is_active=True,
            token_version=0,
        )
        db.add(user)
        await db.flush()
        workspace = BuildWorkspace(
            user_id=user.id,
            name=name,
            path=str(tmp_path),
            root_path=str(tmp_path),
            slug=slug or f"pa-{uuid.uuid4().hex[:6]}",
            capabilities={},
            meta={"managed": True},
        )
        db.add(workspace)
        await db.flush()
        session = BuildSession(
            workspace_id=workspace.id,
            user_id=user.id,
            title="持续 repo 会话",
            kind="build",
            status="idle",
        )
        db.add(session)
        await db.commit()
        await db.refresh(user)
        await db.refresh(workspace)
        await db.refresh(session)
        return user, workspace, session


def _req(token: str) -> Request:
    return Request({"type": "http", "headers": [(b"authorization", f"Bearer {token}".encode())]})


def test_project_brief_injection_revision_candidate_and_budget(monkeypatch, tmp_path):
    async def run(factory):
        user, workspace, session = await _seed(factory, tmp_path)
        async with factory() as db:
            await project_state.append_project_log(
                db,
                workspace_id=workspace.id,
                user_id=user.id,
                kind="decision",
                status="applied",
                summary="登录改用 cookie 会话",
                payload={"text": "登录改用 cookie 会话"},
                source={"session_id": str(session.id)},
                actor="user",
            )
            await project_state.append_project_log(
                db,
                workspace_id=workspace.id,
                user_id=user.id,
                kind="constraint",
                status="candidate",
                summary="不得引入 redis 新依赖",
                payload={"text": "不得引入 redis 新依赖"},
                source={"session_id": str(session.id)},
                actor="agent",
            )
            first = await project_context.brief_for_session(db, session)
            assert "<project_state" in first
            assert "登录改用 cookie 会话" in first
            assert "不得引入 redis 新依赖" not in first
            # 同 revision 不重复注入
            assert await project_context.brief_for_session(db, session) == ""
            # revision 变化后再注入
            await project_state.append_project_log(
                db,
                workspace_id=workspace.id,
                user_id=user.id,
                kind="note",
                status="applied",
                summary="新增回归检查脚本",
                payload={"text": "新增回归检查脚本"},
            )
            second = await project_context.brief_for_session(db, session)
            assert "新增回归检查脚本" in second and "不得引入 redis" not in second
            # creator/禁用开关跳过
            creator = BuildSession(
                workspace_id=workspace.id,
                user_id=user.id,
                title="creator",
                kind="creator",
                status="idle",
            )
            db.add(creator)
            await db.commit()
            await db.refresh(creator)
            assert await project_context.brief_for_session(db, creator) == ""
            workspace.meta = {**(workspace.meta or {}), "pa_project_brief_enabled": False}
            await db.commit()
            assert await project_context.brief_for_session(db, session) == ""
            workspace.meta = {"managed": True}
            await db.commit()
            monkeypatch.setenv("AMETRINE_PA_PROJECT_BRIEF_CHARS", "260")
            for i in range(6):
                await project_state.append_project_log(
                    db,
                    workspace_id=workspace.id,
                    user_id=user.id,
                    kind="decision",
                    status="applied",
                    summary=f"很长的决策 {i} " + ("x" * 180),
                    payload={"text": f"很长的决策 {i} " + ("x" * 180)},
                )
            session.meta = {**(session.meta or {})}
            session.meta.pop("pa_state_revision_injected", None)
            budgeted = await project_context.brief_for_session(db, session)
            assert budgeted and len(budgeted) <= 320
            # compose prompt 把项目 brief 作为资料附加
            prompt, _images = EngineSupervisor._compose_prompt(
                "hi", [], project_context_text=budgeted
            )
            assert "hi" in prompt and "<project_state" in prompt

    _with_db(monkeypatch, run)


def test_build_project_tools_scope_and_update_rules(monkeypatch, tmp_path):
    async def run(factory):
        user, workspace, session = await _seed(factory, tmp_path)
        other_user, other_ws, other_session = await _seed(
            factory, tmp_path / "other", name="Other Repo"
        )
        async with factory() as db:
            grant = await gateway.issue_runtime_grant(
                db,
                user,
                session_id=str(session.id),
                workspace_id=str(workspace.id),
                extra_scopes=("build:project",),
            )
            # note -> applied，decision/constraint -> candidate
            note = await build_controller.build_project_update(
                build_controller.BuildProjectUpdateIn(kind="note", text="补充 README 示例"),
                _req(grant.token),
                db,
            )
            assert note["status"] == "applied"
            decision = await build_controller.build_project_update(
                build_controller.BuildProjectUpdateIn(kind="decision", text="使用 SQLite 本地缓存"),
                _req(grant.token),
                db,
            )
            assert decision["status"] == "candidate"
            constraint = await build_controller.build_project_update(
                build_controller.BuildProjectUpdateIn(kind="constraint", text="不写全局锁"),
                _req(grant.token),
                db,
            )
            assert constraint["status"] == "candidate"
            logs = (
                await db.execute(
                    select(PaProjectLog).where(PaProjectLog.workspace_id == workspace.id)
                )
            ).scalars().all()
            by_summary = {row.summary: row for row in logs}
            assert by_summary["补充 README 示例"].status == "applied"
            assert by_summary["补充 README 示例"].session_id == session.id
            assert by_summary["使用 SQLite 本地缓存"].status == "candidate"
            assert by_summary["使用 SQLite 本地缓存"].actor == "agent"
            state = await build_controller.build_project_state(
                _req(grant.token), "all", db
            )
            assert "补充 README 示例" in state["brief"]
            assert "使用 SQLite 本地缓存" not in state["brief"]
            assert any("SQLite" in item["summary"] for item in state["candidates"])
            # 任务归属：带 task_id 的更新必须属于当前会话/用户
            task = PaTask(
                user_id=user.id,
                title="直接任务",
                goal="g",
                workspace_id=workspace.id,
                session_id=session.id,
                build_session_id=session.id,
            )
            db.add(task)
            await db.commit()
            await db.refresh(task)
            linked = await build_controller.build_project_update(
                build_controller.BuildProjectUpdateIn(
                    kind="note", text="与工作项关联", task_id=str(task.id)
                ),
                _req(grant.token),
                db,
            )
            assert linked["status"] == "applied"
            row = await db.get(PaProjectLog, linked["log_id"])
            assert row.task_id == task.id
            foreign_task = PaTask(
                user_id=other_user.id,
                title="别人的任务",
                goal="g",
                workspace_id=other_ws.id,
                session_id=other_session.id,
                build_session_id=other_session.id,
            )
            db.add(foreign_task)
            await db.commit()
            await db.refresh(foreign_task)
            with pytest.raises(HTTPException) as bad_task:
                await build_controller.build_project_update(
                    build_controller.BuildProjectUpdateIn(
                        kind="note", text="越界", task_id=str(foreign_task.id)
                    ),
                    _req(grant.token),
                    db,
                )
            assert bad_task.value.status_code == 404
            # /build/context project section
            ctx = await build_controller.build_context(_req(grant.token), "project", db)
            assert "补充 README 示例" in ctx["project_context"]
            assert ctx["project_state"]["workspace_id"] == str(workspace.id)
            # 无 scope 403
            no_scope = await gateway.issue_runtime_grant(
                db, user, session_id=str(session.id), workspace_id=str(workspace.id)
            )
            with pytest.raises(HTTPException) as forbidden:
                await build_controller.build_project_state(_req(no_scope.token), "all", db)
            assert forbidden.value.status_code == 403
            # 无效 token 401
            with pytest.raises(HTTPException) as invalid:
                await build_controller.build_project_state(_req("not-a-token"), "all", db)
            assert invalid.value.status_code == 401
            # creator 会话无项目权限
            creator = BuildSession(
                workspace_id=workspace.id,
                user_id=user.id,
                title="creator",
                kind="creator",
                status="idle",
            )
            db.add(creator)
            await db.commit()
            await db.refresh(creator)
            creator_grant = await gateway.issue_runtime_grant(
                db,
                user,
                session_id=str(creator.id),
                workspace_id=str(workspace.id),
                extra_scopes=("build:project",),
            )
            with pytest.raises(HTTPException) as creator_denied:
                await build_controller.build_project_state(_req(creator_grant.token), "all", db)
            assert creator_denied.value.status_code == 403

    _with_db(monkeypatch, run)


def test_amy_project_question_context_meta_and_isolation(monkeypatch, tmp_path):
    async def run(factory):
        user, workspace, session = await _seed(
            factory, tmp_path, name="Ametrine Repo", slug="ametrine-repo"
        )
        other_user, other_ws, _ = await _seed(factory, tmp_path / "other", name="Hidden Repo")
        async with factory() as db:
            await project_state.append_project_log(
                db,
                workspace_id=workspace.id,
                user_id=user.id,
                kind="decision",
                status="applied",
                summary="使用 dsh 内核",
                payload={"text": "使用 dsh 内核"},
            )
            log, _ = await project_state.append_project_log(
                db,
                workspace_id=workspace.id,
                user_id=user.id,
                session_id=session.id,
                kind="checkpoint",
                status="applied",
                summary="完成登录修复并跑通测试",
                payload={"changed_files": ["login.py"]},
                source={"from_seq": 0, "to_seq": 3},
            )
            # 显式 project_id
            text1, meta1 = await amy_project_context(
                db, user, "现在做到哪了？", str(workspace.id)
            )
            assert "<project_context" in text1 and "使用 dsh 内核" in text1
            assert "完成登录修复" in text1
            assert meta1["projects"][0]["id"] == str(workspace.id)
            assert meta1["projects"][0]["checkpoint_ids"] == [int(log.id)]
            assert str(session.id) in meta1["projects"][0]["session_ids"]
            # 名称精确命中
            text2, meta2 = await amy_project_context(
                db, user, "Ametrine Repo 还有什么没做？"
            )
            assert meta2["projects"][0]["id"] == str(workspace.id)
            # 无命中不注入
            assert await amy_project_context(db, user, "今天天气如何") == ("", {})
            # 他人项目不泄漏
            assert await amy_project_context(db, user, "看看", str(other_ws.id)) == ("", {})
            hidden_text, hidden_meta = await amy_project_context(
                db, other_user, "Hidden Repo", str(other_ws.id)
            )
            assert hidden_meta["projects"][0]["id"] == str(other_ws.id)
            assert "Ametrine Repo" not in hidden_text and "使用 dsh 内核" not in hidden_text
            # 超长内容受预算截断
            huge = "长" * 5000
            await project_state.append_project_log(
                db,
                workspace_id=workspace.id,
                user_id=user.id,
                kind="note",
                status="applied",
                summary=huge,
                payload={"text": huge},
            )
            bounded, _ = await amy_project_context(
                db, user, "总结", str(workspace.id)
            )
            assert len(bounded) < 4000

    _with_db(monkeypatch, run)


def test_primary_session_dispatch_targets_and_task_filters(monkeypatch, tmp_path):
    async def run(factory):
        user, workspace, main_session = await _seed(factory, tmp_path)
        other_user, other_ws, other_session = await _seed(
            factory, tmp_path / "other", name="Other"
        )
        async with factory() as db:
            svc = PaProjectService(db)
            setout = await svc.set_primary_session(
                user, str(workspace.id), str(main_session.id)
            )
            assert setout["primary_session_id"] == str(main_session.id)
            loaded = await db.get(BuildWorkspace, workspace.id)
            assert (loaded.meta or {})["pa_primary_session_id"] == str(main_session.id)
            detail = await svc.get_project(user, str(workspace.id))
            assert detail["project"]["primary_session_id"] == str(main_session.id)
            # 他人/它项目会话 404
            with pytest.raises(HTTPException) as cross:
                await svc.set_primary_session(
                    user, str(workspace.id), str(other_session.id)
                )
            assert cross.value.status_code == 404
            # creator 会话拒绝
            creator = BuildSession(
                workspace_id=workspace.id,
                user_id=user.id,
                title="creator",
                kind="creator",
                status="idle",
            )
            db.add(creator)
            await db.commit()
            await db.refresh(creator)
            with pytest.raises(HTTPException) as creator_err:
                await svc.set_primary_session(user, str(workspace.id), str(creator.id))
            assert creator_err.value.status_code == 422

            sup = FakeSupervisor()
            task_svc = PaTaskService(db)
            before_sessions = int(
                (await db.execute(select(func.count()).select_from(BuildSession))).scalar_one()
            )
            task1 = await task_svc._create_task(
                user,
                TaskSpecIn(
                    title="继续主会话",
                    goal="检查当前工作区并继续",
                    project_ref={"project_id": str(workspace.id)},
                ),
                start=True,
                supervisor=sup,
            )
            assert task1.session_id == main_session.id
            assert task1.workspace_id == workspace.id
            assert task1.build_session_id == main_session.id
            assert sup.started[-1]["session_id"] == str(main_session.id)
            after_sessions = int(
                (await db.execute(select(func.count()).select_from(BuildSession))).scalar_one()
            )
            assert after_sessions == before_sessions  # 没有新建 BuildSession
            # 任务查询按 workspace/session 过滤
            listed = await task_svc.list_tasks(
                user, workspace_id=str(workspace.id), session_id=str(main_session.id)
            )
            assert [item["id"] for item in listed["items"]] == [str(task1.id)]
            assert listed["items"][0]["workspace_id"] == str(workspace.id)
            assert listed["items"][0]["session_id"] == str(main_session.id)

            # 指定他人/它项目 session 404
            with pytest.raises(HTTPException) as bad_session:
                await task_svc._create_task(
                    user,
                    TaskSpecIn(
                        title="越界",
                        goal="g",
                        project_ref={"project_id": str(workspace.id)},
                        dispatch_mode="existing_session",
                        session_id=str(other_session.id),
                    ),
                    start=False,
                    supervisor=sup,
                )
            assert bad_session.value.status_code == 404

            # 同会话活跃任务存在时 existing_session 拒绝；auto 回退新会话
            with pytest.raises(HTTPException) as busy:
                await task_svc._create_task(
                    user,
                    TaskSpecIn(
                        title="抢会话",
                        goal="g",
                        project_ref={"project_id": str(workspace.id)},
                        dispatch_mode="existing_session",
                        session_id=str(main_session.id),
                    ),
                    start=False,
                    supervisor=sup,
                )
            assert busy.value.status_code == 409
            task_auto = await task_svc._create_task(
                user,
                TaskSpecIn(
                    title="自动回退新会话",
                    goal="g",
                    project_ref={"project_id": str(workspace.id)},
                ),
                start=True,
                supervisor=sup,
            )
            assert task_auto.session_id != main_session.id
            assert sup.started[-1]["session_id"] == str(task_auto.session_id)

            # new_session 显式新建会话；new_worktree 走 worktree 流程
            task_new = await task_svc._create_task(
                user,
                TaskSpecIn(
                    title="新会话",
                    goal="g",
                    project_ref={"project_id": str(workspace.id)},
                    dispatch_mode="new_session",
                ),
                start=True,
                supervisor=sup,
            )
            assert task_new.session_id not in (main_session.id, task_auto.session_id)
            sess_new = await db.get(BuildSession, uuid.UUID(str(task_new.session_id)))
            assert sess_new is not None and sess_new.workspace_id == workspace.id

            wt_dir = tmp_path / "wt-task"
            monkeypatch.setattr(worktree, "worktree_dir_for", lambda *a, **k: wt_dir)
            monkeypatch.setattr(
                worktree,
                "create_worktree",
                lambda base, target, ref="HEAD": (
                    target.mkdir(parents=True, exist_ok=True)
                    or {"toplevel": str(target)}
                ),
            )
            task_wt = await task_svc._create_task(
                user,
                TaskSpecIn(
                    title="独立 worktree",
                    goal="g",
                    project_ref={"project_id": str(workspace.id)},
                    dispatch_mode="new_worktree",
                ),
                start=True,
                supervisor=sup,
            )
            wt_session = await db.get(BuildSession, task_wt.session_id)
            wt_ws = await db.get(BuildWorkspace, wt_session.workspace_id)
            assert wt_ws is not None and wt_ws.kind == "worktree"
            assert wt_ws.parent_workspace_id == workspace.id
            assert task_wt.workspace_id == workspace.id
            assert task_wt.session_id is not None

            # 无主会话且无会话的项目 auto -> 新会话
            fresh_ws = BuildWorkspace(
                user_id=user.id,
                name="Fresh Repo",
                path=str(tmp_path / "fresh"),
                root_path=str(tmp_path / "fresh"),
                slug=f"fresh-{uuid.uuid4().hex[:5]}",
                capabilities={},
                meta={"managed": True},
            )
            db.add(fresh_ws)
            await db.commit()
            await db.refresh(fresh_ws)
            fresh_task = await task_svc._create_task(
                user,
                TaskSpecIn(
                    title="新项目任务",
                    goal="g",
                    project_ref={"project_id": str(fresh_ws.id)},
                ),
                start=True,
                supervisor=sup,
            )
            fresh_sess = await db.get(
                BuildSession, uuid.UUID(str(fresh_task.session_id))
            )
            assert fresh_sess.workspace_id == fresh_ws.id

            # 旧 workspace_mode=worktree 映射到 new_worktree
            wt_dir2 = tmp_path / "wt-legacy"
            monkeypatch.setattr(worktree, "worktree_dir_for", lambda *a, **k: wt_dir2)
            task_legacy_wt = await task_svc._create_task(
                user,
                TaskSpecIn(
                    title="旧 worktree",
                    goal="g",
                    project_ref={
                        "project_id": str(fresh_ws.id),
                        "workspace_mode": "worktree",
                    },
                ),
                start=False,
                supervisor=sup,
            )
            legacy_session = await db.get(BuildSession, task_legacy_wt.session_id)
            legacy_ws = await db.get(BuildWorkspace, legacy_session.workspace_id)
            assert legacy_ws is not None and legacy_ws.kind == "worktree"

    _with_db(monkeypatch, run)


def test_multi_task_same_session_tool_routing_and_bridge(monkeypatch, tmp_path):
    async def run(factory):
        user, workspace, session = await _seed(factory, tmp_path)
        other_user, other_ws, other_session = await _seed(
            factory, tmp_path / "other", name="Other"
        )
        sup = FakeSupervisor()
        async with factory() as db:
            svc = PaTaskService(db)
            task1 = await svc._create_task(
                user,
                TaskSpecIn(
                    title="第一项",
                    goal="完成第一项",
                    project_ref={"project_id": str(workspace.id)},
                    dispatch_mode="existing_session",
                    session_id=str(session.id),
                ),
                start=True,
                supervisor=sup,
            )
            assert task1.session_id == session.id
            # 完成第一项，释放会话活跃槽
            await svc.submit_report(
                task1,
                TaskReportIn(state="ready", summary="第一项完成"),
                source="worker",
            )
            await svc.control_task(
                user,
                str(task1.id),
                TaskControlIn(action="done"),
                supervisor=sup,
            )
            task2 = await svc._create_task(
                user,
                TaskSpecIn(
                    title="第二项",
                    goal="完成第二项",
                    project_ref={"project_id": str(workspace.id)},
                    dispatch_mode="existing_session",
                    session_id=str(session.id),
                ),
                start=True,
                supervisor=sup,
            )
            assert task2.session_id == session.id and task2.id != task1.id
            sess = await db.get(BuildSession, session.id)
            assert (sess.meta or {})["pa_active_task_id"] == str(task2.id)
            grant = await gateway.issue_runtime_grant(
                db,
                user,
                session_id=str(session.id),
                workspace_id=str(workspace.id),
                extra_scopes=("pa:agent",),
            )
            # 不带 task_id -> 活跃任务 task2
            active_report = await pa_tool_task_report(
                TaskReportIn(state="progress", summary="第二项进展"),
                _req(grant.token),
                db,
            )
            assert active_report["report"]["task_id"] == str(task2.id)
            # 带 task_id -> 明确归属 task1，不串
            explicit_report = await pa_tool_task_report(
                TaskReportIn(
                    state="progress", summary="补记第一项", task_id=str(task1.id)
                ),
                _req(grant.token),
                db,
            )
            assert explicit_report["report"]["task_id"] == str(task1.id)
            # 别人的任务 id 不能操作
            foreign = PaTask(
                user_id=other_user.id,
                title="别人的",
                goal="g",
                workspace_id=other_ws.id,
                session_id=other_session.id,
                build_session_id=other_session.id,
            )
            db.add(foreign)
            await db.commit()
            await db.refresh(foreign)
            with pytest.raises(HTTPException) as foreign_err:
                await pa_tool_task_report(
                    TaskReportIn(state="progress", summary="越界", task_id=str(foreign.id)),
                    _req(grant.token),
                    db,
                )
            assert foreign_err.value.status_code == 404
            # 桥接 run_finished 落在活跃 task2，而不是旧 task1
            await pa_bridge.on_run_finished(session.id, None, status="done")
            ev2 = (
                await db.execute(
                    select(PaTaskEvent).where(
                        PaTaskEvent.task_id == task2.id,
                        PaTaskEvent.type == "task/run_finished",
                    )
                )
            ).scalars().all()
            ev1 = (
                await db.execute(
                    select(PaTaskEvent).where(
                        PaTaskEvent.task_id == task1.id,
                        PaTaskEvent.type == "task/run_finished",
                    )
                )
            ).scalars().all()
            assert len(ev2) == 1 and len(ev1) == 0

    _with_db(monkeypatch, run)


def test_mobile_dispatch_target_defaults_and_whitelist():
    from pydantic import ValidationError
    from src.mobile.dto import MobileTaskCreateIn

    body = MobileTaskCreateIn(goal="继续项目", request_id="req-mobile-12345678")
    assert body.dispatch_mode == "auto"
    assert body.session_id is None
    pinned = MobileTaskCreateIn(
        goal="继续主会话",
        request_id="req-mobile-12345679",
        dispatch_mode="existing_session",
        session_id="00000000-0000-0000-0000-000000000001",
    )
    assert pinned.dispatch_mode == "existing_session"
    with pytest.raises(ValidationError):
        MobileTaskCreateIn(
            goal="x", request_id="req-mobile-12345670", dispatch_mode="new_worktree"
        )
    # 非白名单危险字段仍被拒绝
    with pytest.raises(ValidationError):
        MobileTaskCreateIn(
            goal="x", request_id="req-mobile-12345671", context_refs=[]
        )
