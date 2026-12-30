"""M2-T1：Amy 隐藏会话绑定、工作区解析、策略同步与纯问答 checkpoint 降噪。"""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.agent.policy import AgentPolicy, AgentPolicyPatch, apply_policy_patch, ToolGroupPolicy
from src.amy import agent_runtime as amy_runtime
from src.build import dsh as dsh_module
from src.build import service as build_service_module
from src.config import postgre_addr
from src.conversation.service import ConversationService
from src.models import (
    Base,
    BuildEvent,
    BuildSession,
    BuildWorkspace,
    Conversation,
    Message,
    PaProjectJob,
    Role,
    User,
)
from src.build.projects import list_projects as list_visible_projects, resolve_default_project
from src.build.service import BuildService
from src.mobile import dispatch as mobile_dispatch
from src.pa import project_sync
from src.pa.project_service import PaProjectService


async def _noop_record(**kwargs):
    return None


def _with_db(monkeypatch, callback):
    monkeypatch.setattr(build_service_module.activity, "record", _noop_record)
    schema = f"test_agent_binding_{uuid.uuid4().hex[:8]}"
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


async def _seed(factory, tmp_path: Path, *, workspace_count: int = 1):
    async with factory() as db:
        role = Role(name="user")
        db.add(role)
        await db.flush()
        user = User(
            name=f"amy-{uuid.uuid4().hex[:6]}",
            password="x",
            role_id=role.id,
            is_active=True,
            token_version=0,
            preferences={},
        )
        other = User(
            name=f"other-{uuid.uuid4().hex[:6]}",
            password="x",
            role_id=role.id,
            is_active=True,
            token_version=0,
            preferences={},
        )
        db.add_all([user, other])
        await db.flush()
        workspaces = []
        for i in range(workspace_count):
            root = tmp_path / f"ws{i}"
            root.mkdir(parents=True, exist_ok=True)
            ws = BuildWorkspace(
                user_id=user.id,
                name=f"Alpha Project {i}",
                path=str(root),
                root_path=str(root),
                slug=f"alpha-{i}-{uuid.uuid4().hex[:5]}",
                capabilities={},
                meta={"managed": True},
            )
            db.add(ws)
            workspaces.append(ws)
        await db.commit()
        await db.refresh(user)
        await db.refresh(other)
        for ws in workspaces:
            await db.refresh(ws)
        conversation = Conversation(
            id=uuid.uuid4(), title="thread", mode="amy", user_id=user.id, meta={}
        )
        db.add(conversation)
        await db.commit()
        await db.refresh(conversation)
        return SimpleSeed(
            user=user,
            other=other,
            workspaces=workspaces,
            conversation=conversation,
        )


class SimpleSeed:
    def __init__(self, *, user, other, workspaces, conversation):
        self.user = user
        self.other = other
        self.workspaces = workspaces
        self.conversation = conversation


def test_workspace_resolution_project_name_ambiguity_and_default(monkeypatch, tmp_path):
    root = tmp_path / "roots"
    root.mkdir()
    monkeypatch.setenv("AMETRINE_BUILD_PROJECT_ROOTS", str(root))
    monkeypatch.setenv("AMETRINE_BUILD_PROJECTS_ROOT", str(root / "managed"))
    monkeypatch.setattr("src.build.dsh.get_supervisor", lambda: SimpleSup())

    async def run(factory):
        seed = await _seed(factory, tmp_path, workspace_count=2)
        policy = AgentPolicy()
        async with factory() as db:
            user = await db.get(User, seed.user.id)
            other = await db.get(User, seed.other.id)
            ws0 = await db.get(BuildWorkspace, seed.workspaces[0].id)
            ws1 = await db.get(BuildWorkspace, seed.workspaces[1].id)
            # explicit project_id
            got, reason = await amy_runtime.resolve_agent_workspace(
                db, user, project_id=str(ws0.id), message="", policy=policy
            )
            assert got.id == ws0.id and reason == "project_id"
            # other user's project -> 404
            with pytest.raises(HTTPException) as denied:
                await amy_runtime.resolve_agent_workspace(
                    db, other, project_id=str(ws0.id), message="", policy=policy
                )
            assert denied.value.status_code == 404
            # archived -> 422
            ws0.archived_at = __import__("datetime").datetime.now(
                __import__("datetime").timezone.utc
            )
            await db.commit()
            with pytest.raises(HTTPException) as archived:
                await amy_runtime.resolve_agent_workspace(
                    db, user, project_id=str(ws0.id), message="", policy=policy
                )
            assert archived.value.status_code == 422
            ws0.archived_at = None
            await db.commit()
            # unique name match
            got, reason = await amy_runtime.resolve_agent_workspace(
                db, user, project_id=None, message="继续 Alpha Project 1 的工作", policy=policy
            )
            assert got.id == ws1.id and reason == "project_name"
            # ambiguous name match -> 422，不猜
            with pytest.raises(HTTPException) as ambiguous:
                await amy_runtime.resolve_agent_workspace(
                    db, user, project_id=None,
                    message="比较 Alpha Project 0 和 Alpha Project 1",
                    policy=policy,
                )
            assert ambiguous.value.status_code == 422
            # no match -> 用户可见的默认项目（不再创建隐藏 agent_default 工作区）
            default_ws, reason = await amy_runtime.resolve_agent_workspace(
                db, user, project_id=None, message="今天天气如何", policy=policy
            )
            assert reason == "default_project"
            assert str(default_ws.id) in {str(ws0.id), str(ws1.id)}
            assert (default_ws.meta or {}).get("agent_default") is not True
            reused, reason2 = await amy_runtime.resolve_agent_workspace(
                db, user, project_id=None, message="另一个无关问题", policy=policy
            )
            assert reused.id == default_ws.id and reason2 == "default_project"
            # 默认项目出现在 PA 项目列表，可被用户看见与切换
            listing = await PaProjectService(db).list_projects(user)
            listed_ids = {item["id"] for item in listing["items"]}
            assert str(default_ws.id) in listed_ids
            assert str(ws1.id) in listed_ids

    _with_db(monkeypatch, run)


def test_legacy_agent_default_workspace_shares_visible_set_and_default(monkeypatch, tmp_path):
    """旧 agent_default 元数据不再隐藏 workspace：PA/Build/Mobile/默认解析同一可见集合。"""
    import datetime as _dt

    async def run(factory):
        seed = await _seed(factory, tmp_path, workspace_count=1)
        async with factory() as db:
            user = await db.get(User, seed.user.id)
            ws0 = seed.workspaces[0]
            legacy_root = tmp_path / "legacy"
            legacy_root.mkdir()
            legacy = BuildWorkspace(
                user_id=user.id,
                name="Legacy Default Space",
                path=str(legacy_root),
                root_path=str(legacy_root),
                slug=f"legacy-{uuid.uuid4().hex[:5]}",
                capabilities={},
                meta={"managed": True, "agent_default": True},
            )
            archived_root = tmp_path / "archived"
            archived_root.mkdir()
            archived = BuildWorkspace(
                user_id=user.id,
                name="Archived Space",
                path=str(archived_root),
                root_path=str(archived_root),
                slug=f"archived-{uuid.uuid4().hex[:5]}",
                capabilities={},
                meta={"managed": True},
                archived_at=_dt.datetime.now(_dt.timezone.utc),
            )
            worktree_root = tmp_path / "worktree"
            worktree_root.mkdir()
            worktree = BuildWorkspace(
                user_id=user.id,
                name="Internal Worktree",
                path=str(worktree_root),
                root_path=str(worktree_root),
                slug=f"worktree-{uuid.uuid4().hex[:5]}",
                capabilities={},
                kind="worktree",
                meta={"worktree_of": str(ws0.id)},
            )
            db.add_all([legacy, archived, worktree])
            await db.commit()
            await db.refresh(legacy)

            visible = await list_visible_projects(db, user)
            assert [row.id for row in visible] == [legacy.id, ws0.id]
            assert (await resolve_default_project(db, user)).id == legacy.id

            build_ids = {item["id"] for item in await BuildService(db).list_workspaces(user)}
            assert build_ids == {str(legacy.id), str(ws0.id)}

            pa_listing = await PaProjectService(db).list_projects(user)
            assert {item["id"] for item in pa_listing["items"]} == {str(legacy.id), str(ws0.id)}

            options = await mobile_dispatch.get_dispatch_options(db, user)
            assert {item["id"] for item in options["workspaces"]} == {str(legacy.id), str(ws0.id)}
            assert options["default_workspace_id"] == str(legacy.id)

            policy = AgentPolicy()
            matched, reason = await amy_runtime.resolve_agent_workspace(
                db, user, project_id=None,
                message="继续 Legacy Default Space 的工作", policy=policy,
            )
            assert reason == "project_name" and matched.id == legacy.id
            default_ws, reason = await amy_runtime.resolve_agent_workspace(
                db, user, project_id=None, message="无关问题", policy=policy
            )
            assert reason == "default_project" and default_ws.id == legacy.id

    _with_db(monkeypatch, run)


class SimpleSup:
    def __init__(self):
        self.reset = []

    async def reset_session_runtime(self, sid):
        self.reset.append(sid)
        return True


def test_binding_lifecycle_seed_switch_and_conversation_delete(monkeypatch, tmp_path):
    root = tmp_path / "roots"
    root.mkdir()
    monkeypatch.setenv("AMETRINE_BUILD_PROJECT_ROOTS", str(root))
    monkeypatch.setenv("AMETRINE_BUILD_PROJECTS_ROOT", str(root / "managed"))
    fake_sup = SimpleSup()
    monkeypatch.setattr("src.build.dsh.get_supervisor", lambda: fake_sup)

    async def run(factory):
        seed = await _seed(factory, tmp_path, workspace_count=2)
        policy = AgentPolicy()
        async with factory() as db:
            user = await db.get(User, seed.user.id)
            conv = await db.get(Conversation, seed.conversation.id)
            ws0 = await db.get(BuildWorkspace, seed.workspaces[0].id)
            ws1 = await db.get(BuildWorkspace, seed.workspaces[1].id)
            current_msg = Message(
                conversation_id=conv.id, role="user", content="现在的问题", status="done", meta={}
            )
            old_user = Message(
                conversation_id=conv.id, role="user", content="以前的问题", status="done", meta={}
            )
            old_ai = Message(
                conversation_id=conv.id, role="assistant", content="以前的回答", status="done", meta={}
            )
            db.add_all([old_user, old_ai, current_msg])
            await db.commit()
            await db.refresh(current_msg)
            await db.refresh(old_user)
            await db.refresh(old_ai)

            first = await amy_runtime.ensure_conversation_binding(
                db, user, conv,
                project_id=str(ws0.id), message="现在的问题", policy=policy,
                exclude_message_id=str(current_msg.id),
            )
            assert first.created is True
            assert first.session.user_id == user.id
            assert first.session.workspace_id == ws0.id
            assert (first.session.meta or {}).get("surface") == "amy"
            assert (first.session.meta or {}).get("conversation_id") == str(conv.id)
            assert "以前的问题" in first.seed_text and "以前的回答" in first.seed_text
            assert "现在的问题" not in first.seed_text
            await db.refresh(conv)
            assert (conv.meta or {})["agent_session_id"] == str(first.session.id)
            # Build 默认列表看不到；主会话候选也不选它
            listed = await build_service_module.BuildService(db).list_sessions(user, limit=20)
            assert str(first.session.id) not in {item["id"] for item in listed["items"]}

            # 同项目复用同一绑定，不重复 seed
            second = await amy_runtime.ensure_conversation_binding(
                db, user, conv,
                project_id=str(ws0.id), message="继续", policy=policy,
            )
            assert second.created is False and second.session.id == first.session.id
            assert second.seed_text == ""

            # 切项目 -> 新隐藏会话 + 归档旧会话 + 线程指针更新
            switched = await amy_runtime.ensure_conversation_binding(
                db, user, conv,
                project_id=str(ws1.id), message="换项目", policy=policy,
            )
            assert switched.created is True
            assert switched.session.id != first.session.id
            assert switched.session.workspace_id == ws1.id
            await db.refresh(first.session)
            assert first.session.archived is True
            assert (first.session.meta or {}).get("archived_reason") == "agent_workspace_changed"
            await db.refresh(conv)
            assert (conv.meta or {})["agent_session_id"] == str(switched.session.id)
            assert fake_sup.reset and fake_sup.reset[-1] == str(first.session.id)

            # 策略变更：更新会话 meta 并重置 runtime；同策略不重复重置
            changed_policy = apply_policy_patch(
                policy, AgentPolicyPatch(tool_groups={"web": ToolGroupPolicy(enabled=False)})
            )
            before_resets = len(fake_sup.reset)
            assert await amy_runtime.sync_session_policy(db, switched.session, policy) is False
            assert len(fake_sup.reset) == before_resets
            assert await amy_runtime.sync_session_policy(db, switched.session, changed_policy) is True
            await db.refresh(switched.session)
            assert (switched.session.meta or {})["agent_policy"]["tool_groups"]["web"]["enabled"] is False
            assert fake_sup.reset[-1] == str(switched.session.id)
            assert await amy_runtime.sync_session_policy(db, switched.session, changed_policy) is False

            # 删除线程：归档隐藏会话并关闭 runtime
            deleted = await ConversationService(db).delete_conversation(conv.id, user.id)
            assert deleted is True
            await db.refresh(switched.session)
            assert switched.session.archived is True
            assert (switched.session.meta or {}).get("archived_reason") == "conversation_deleted"
            assert fake_sup.reset[-1] == str(switched.session.id)
            # 跨用户不能绑定/操作别人的线程
            other = await db.get(User, seed.other.id)
            conv2 = Conversation(
                id=uuid.uuid4(), title="other thread", mode="amy", user_id=user.id, meta={}
            )
            db.add(conv2)
            await db.commit()
            with pytest.raises(HTTPException) as cross:
                await amy_runtime.ensure_conversation_binding(
                    db, other, conv2, project_id=str(ws0.id), message="hi", policy=policy
                )
            assert cross.value.status_code == 403

    _with_db(monkeypatch, run)


def test_hidden_amy_checkpoint_skipped_for_pure_qa_and_tagged_when_work(monkeypatch, tmp_path):
    async def run(factory):
        seed = await _seed(factory, tmp_path, workspace_count=1)
        async with factory() as db:
            user = await db.get(User, seed.user.id)
            ws = await db.get(BuildWorkspace, seed.workspaces[0].id)
            hidden = BuildSession(
                workspace_id=ws.id,
                user_id=user.id,
                title="Amy",
                kind="build",
                status="idle",
                meta={"surface": "amy", "conversation_id": "c1"},
            )
            visible = BuildSession(
                workspace_id=ws.id,
                user_id=user.id,
                title="Build",
                kind="build",
                status="idle",
            )
            db.add_all([hidden, visible])
            await db.flush()
            db.add_all(
                [
                    BuildEvent(
                        session_id=hidden.id,
                        seq=1,
                        type="assistant/message",
                        payload={"data": {"text": "普通问答回答"}},
                    ),
                    BuildEvent(
                        session_id=hidden.id,
                        seq=2,
                        type="tool/call",
                        payload={"data": {"name": "web_search", "arguments": {"query": "天气"}}},
                    ),
                    BuildEvent(
                        session_id=visible.id,
                        seq=1,
                        type="assistant/message",
                        payload={"data": {"text": "普通 Build 回答"}},
                    ),
                ]
            )
            await db.commit()
            await db.refresh(hidden)
            await db.refresh(visible)

            # 纯问答/只读工具：隐藏 Amy 会话不生成 checkpoint job
            assert await project_sync.enqueue_checkpoint_for_session(
                db, hidden, reason="run:done"
            ) is None
            # 普通 Build 会话行为不变
            job = await project_sync.enqueue_checkpoint_for_session(
                db, visible, reason="run:done"
            )
            assert job is not None and job.kind == "checkpoint"

            # 有写操作 tool/call 后生成 checkpoint，并在 source 标记 surface=amy
            db.add(
                BuildEvent(
                    session_id=hidden.id,
                    seq=3,
                    type="tool/call",
                    payload={"data": {"name": "write", "arguments": {"path": "README.md"}}},
                )
            )
            await db.commit()
            job2 = await project_sync.enqueue_checkpoint_for_session(
                db, hidden, reason="run:done"
            )
            assert job2 is not None
            from src.pa import project_sync as ps

            # 模拟 worker 处理（不调用 LLM/实际 dsh）
            job2.status = "running"
            await db.commit()
            result = await ps.process_job(db, job2)
            assert result["status"] == "done"
            from src.models import PaProjectLog

            log = await db.get(PaProjectLog, result["log_id"])
            assert log is not None and (log.source or {}).get("surface") == "amy"

            # 没有新事件（to_seq 未变）不重复入队
            assert await project_sync.enqueue_checkpoint_for_session(
                db, hidden, reason="again"
            ) is None

    _with_db(monkeypatch, run)


def test_workspace_id_explicit_binding_writes_conversation_meta(monkeypatch, tmp_path):
    root = tmp_path / "roots"
    root.mkdir()
    monkeypatch.setenv("AMETRINE_BUILD_PROJECT_ROOTS", str(root))
    monkeypatch.setenv("AMETRINE_BUILD_PROJECTS_ROOT", str(root / "managed"))
    monkeypatch.setattr("src.build.dsh.get_supervisor", lambda: SimpleSup())

    async def run(factory):
        seed = await _seed(factory, tmp_path, workspace_count=2)
        policy = AgentPolicy()
        async with factory() as db:
            user = await db.get(User, seed.user.id)
            other = await db.get(User, seed.other.id)
            ws1 = await db.get(BuildWorkspace, seed.workspaces[1].id)
            conv = await db.get(Conversation, seed.conversation.id)
            # explicit workspace_id
            got, reason = await amy_runtime.resolve_agent_workspace(
                db, user, project_id=None, workspace_id=str(ws1.id), message="hi", policy=policy
            )
            assert got.id == ws1.id and reason == "workspace_id"
            # other user cannot bind
            with pytest.raises(HTTPException) as denied:
                await amy_runtime.resolve_agent_workspace(
                    db, other, project_id=None, workspace_id=str(ws1.id), message="hi", policy=policy
                )
            assert denied.value.status_code == 404
            # binding stores workspace_id in conversation.meta alongside agent pointers
            binding = await amy_runtime.ensure_conversation_binding(
                db, user, conv, project_id=None, workspace_id=str(ws1.id),
                message="hi", policy=policy,
            )
            await db.refresh(conv)
            assert binding.workspace.id == ws1.id
            assert (conv.meta or {})["workspace_id"] == str(ws1.id)
            assert (conv.meta or {})["agent_workspace_id"] == str(ws1.id)

    _with_db(monkeypatch, run)
