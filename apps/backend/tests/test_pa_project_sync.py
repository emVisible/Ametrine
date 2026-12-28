"""M1：无任务 Build 会话的项目 checkpoint、统一注意力与项目状态基础。"""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.build import service as build_service_module
from src.config import postgre_addr
from src.models import (
    Artifact,
    Base,
    BuildEvent,
    BuildInteraction,
    BuildSession,
    BuildWorkspace,
    PaAttention,
    PaProjectJob,
    PaProjectLog,
    PaProjectState,
    Role,
    User,
)
from src.pa import bridge as pa_bridge
from src.pa import project_state, project_sync
from src.pa.dto import AttentionRespondIn
from src.pa.project_service import PaProjectService
from src.pa.service import PaTaskService


async def _noop_record(**kwargs):
    return None


def _with_db(monkeypatch, callback):
    monkeypatch.setattr(build_service_module.activity, "record", _noop_record)
    schema = f"test_pa_project_{uuid.uuid4().hex[:8]}"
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
        self.responded = []
        self.started = []

    async def respond_interaction(self, user, session_id, interaction_id, response):
        self.responded.append((str(session_id), str(interaction_id), response))
        return {"ok": True}

    async def start_turn(self, *args, **kwargs):
        self.started.append((args, kwargs))
        return {"run_id": "r1", "session_id": str(args[1]) if len(args) > 1 else "", "queued": False}


async def _seed(factory, tmp_path: Path):
    async with factory() as db:
        db.add(Role(id=1, name=f"user-{uuid.uuid4().hex[:4]}"))
        await db.flush()
        user = User(
            name=f"pa-{uuid.uuid4().hex[:6]}",
            password="x",
            role_id=1,
            is_active=True,
            token_version=0,
        )
        db.add(user)
        await db.flush()
        workspace = BuildWorkspace(
            user_id=user.id,
            name="PA Repo",
            path=str(tmp_path),
            root_path=str(tmp_path),
            slug=f"pa-{uuid.uuid4().hex[:6]}",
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


def test_non_task_session_checkpoint_attention_and_project_service(monkeypatch, tmp_path):
    async def run(factory):
        user, workspace, session = await _seed(factory, tmp_path)
        async with factory() as db:
            db.add(
                BuildEvent(
                    session_id=session.id,
                    seq=1,
                    type="ametrine/prompt",
                    payload={"text": "修一下登录 bug"},
                )
            )
            db.add(
                BuildEvent(
                    session_id=session.id,
                    seq=2,
                    type="assistant/message",
                    payload={"data": {"text": "已经修复 login.py 并补充测试。"}},
                )
            )
            db.add(
                BuildEvent(
                    session_id=session.id,
                    seq=3,
                    type="tool/call",
                    payload={"data": {"name": "bash", "arguments": {"command": "pytest -q tests/test_login.py"}}},
                )
            )
            db.add(
                Artifact(
                    session_id=session.id,
                    workspace_id=workspace.id,
                    user_id=user.id,
                    path="login.py",
                    title="login.py",
                    kind="code",
                    size=123,
                    sha256="a" * 64,
                )
            )
            interaction = BuildInteraction(
                session_id=session.id,
                kind="approval",
                request_id="req-1",
                payload={"toolName": "bash", "details": {"summary": "运行测试"}},
                status="pending",
            )
            db.add(interaction)
            await db.commit()
            await db.refresh(interaction)

            await pa_bridge.on_interaction_created(session.id, interaction)

        # 从 PA 回答非任务会话的注意力
        sup = FakeSupervisor()
        async with factory() as db:
            att = (
                await db.execute(
                    select(PaAttention).where(PaAttention.reply_to == str(interaction.id))
                )
            ).scalar_one()
            assert att.task_id is None
            assert att.workspace_id == workspace.id
            assert att.session_id == session.id
            result = await PaTaskService(db).respond_attention(
                user,
                str(att.id),
                AttentionRespondIn(outcome="allowed-once"),
                supervisor=sup,
            )
            assert result["status"] == "answered"
            assert sup.responded and sup.responded[0][0] == str(session.id)

        # run 结束 -> 入队 checkpoint；worker 生成确定性 checkpoint
        async with factory() as db:
            await pa_bridge.on_run_finished(session.id, None, status="done")
            jobs = (
                await db.execute(select(PaProjectJob).where(PaProjectJob.session_id == session.id))
            ).scalars().all()
            assert len(jobs) == 1 and jobs[0].kind == "checkpoint"

        async with factory() as db:
            results = await project_sync.run_due_jobs(db)
            assert len(results) == 1 and results[0]["status"] == "done"

        async with factory() as db:
            logs = (
                await db.execute(
                    select(PaProjectLog).where(
                        PaProjectLog.workspace_id == workspace.id,
                        PaProjectLog.kind == "checkpoint",
                    )
                )
            ).scalars().all()
            assert len(logs) == 1
            log = logs[0]
            assert log.source["from_seq"] == 0
            assert log.source["to_seq"] == 3
            assert "已经修复" in (log.summary or "")
            assert log.payload["user_prompts"] == ["修一下登录 bug"]
            assert log.payload["changed_files"] == ["login.py"]
            assert log.payload["tests"][0]["command"] == "pytest -q tests/test_login.py"
            assert log.payload["interactions"][0]["kind"] == "approval"

            state_row = await db.get(PaProjectState, workspace.id)
            assert state_row is not None and state_row.revision >= 1
            assert state_row.state["recent_changes"]
            assert any(
                item["session_id"] == str(session.id)
                for item in state_row.state["links"]["sessions"]
            )

            # 重复入队同 to_seq 不再生成重复 checkpoint
            before_jobs = int(
                (await db.execute(select(func.count()).select_from(PaProjectJob))).scalar_one()
            )
            job2 = await project_sync.enqueue_checkpoint_for_session(
                db, session, reason="duplicate"
            )
            assert job2 is None
            after_jobs = int(
                (await db.execute(select(func.count()).select_from(PaProjectJob))).scalar_one()
            )
            assert after_jobs == before_jobs

            # 统一注意力列表包含非任务条目与项目/会话标题
            attention = await PaTaskService(db).list_attention(user, status="answered")
            assert attention["items"]
            item = attention["items"][0]
            assert item["source_type"] == "session"
            assert item["project_name"] == "PA Repo"
            assert item["session_title"] == "持续 repo 会话"

            # 项目服务读取
            projects = await PaProjectService(db).list_projects(user)
            mine = next(p for p in projects["items"] if p["id"] == str(workspace.id))
            assert mine["latest_checkpoint"]["session_id"] == str(session.id)
            detail = await PaProjectService(db).get_project(user, str(workspace.id))
            assert detail["state"]["state"]["recent_changes"]
            assert detail["sessions"][0]["latest_checkpoint"]["log_id"] == int(log.id)
            page = await PaProjectService(db).list_session_checkpoints(
                user, str(workspace.id), str(session.id)
            )
            assert page["items"][0]["id"] == int(log.id)

    _with_db(monkeypatch, run)


def test_project_state_entries_candidates_confirm_reject_and_rebuild(monkeypatch, tmp_path):
    async def run(factory):
        user, workspace, _session = await _seed(factory, tmp_path)
        async with factory() as db:
            svc = PaProjectService(db)
            note = await svc.add_entry(user, str(workspace.id), kind="note", text="登录模块优先重构")
            assert note["entry"]["status"] == "applied"
            assert svc_state_focus(note["state"]) == ""

            candidate, _ = await project_state.append_project_log(
                db,
                workspace_id=workspace.id,
                user_id=user.id,
                kind="decision",
                status="candidate",
                summary="决定使用 Redis 缓存会话",
                payload={"text": "决定使用 Redis 缓存会话"},
                actor="agent",
                source={"session_id": "s1"},
            )
            state_mid = await svc.state(user, str(workspace.id))
            assert all(
                item["text"] != "决定使用 Redis 缓存会话"
                for item in state_mid["state"]["decisions"]
            )
            assert any(c["id"] == int(candidate.id) for c in state_mid["candidates"])

            confirmed = await svc.resolve_log(
                user, str(workspace.id), int(candidate.id), action="confirm"
            )
            assert any(
                item["log_id"] == int(candidate.id)
                and item["text"] == "决定使用 Redis 缓存会话"
                for item in confirmed["state"]["state"]["decisions"]
            )
            state_after = await svc.state(user, str(workspace.id))
            assert not any(c["id"] == int(candidate.id) for c in state_after["candidates"])

            # 追加拒绝另一条候选
            candidate2, _ = await project_state.append_project_log(
                db,
                workspace_id=workspace.id,
                user_id=user.id,
                kind="constraint",
                status="candidate",
                summary="禁止使用 ORM",
                payload={"text": "禁止使用 ORM"},
            )
            rejected = await svc.resolve_log(
                user, str(workspace.id), int(candidate2.id), action="reject"
            )
            assert all(
                item["text"] != "禁止使用 ORM"
                for item in rejected["state"]["state"]["constraints"]
            )

            # 重建幂等：revision 不因无变化重建递增
            before_rev = (
                await db.get(PaProjectState, workspace.id)
            ).revision
            rebuilt = await svc.rebuild(user, str(workspace.id))
            assert rebuilt["revision"] == before_rev
            assert any(
                item["text"] == "决定使用 Redis 缓存会话"
                for item in rebuilt["state"]["decisions"]
            )
            # 日志只增不改：共 note + candidate + confirm + candidate2 + reject = 5 行
            count = int(
                (
                    await db.execute(
                        select(func.count())
                        .select_from(PaProjectLog)
                        .where(PaProjectLog.workspace_id == workspace.id)
                    )
                ).scalar_one()
            )
            assert count == 5

    _with_db(monkeypatch, run)


def svc_state_focus(state_out: dict) -> str:
    return str((state_out.get("state") or {}).get("focus") or "")
