"""M1：AgentRuntime 外观、事件归一化、隐藏会话列表过滤与事件流结束语义。"""

from __future__ import annotations

import asyncio
import json
import uuid
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.agent.runtime import AgentRuntime, normalize_event, redact_text
from src.build import live
from src.build.service import BuildService
from src.config import postgre_addr
from src.models import Base, BuildEvent, BuildInput, BuildRun, BuildSession, BuildWorkspace, Role, User


def _with_db(monkeypatch, callback):
    schema = f"test_agent_runtime_{uuid.uuid4().hex[:8]}"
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


def test_normalize_event_shapes_and_secret_redaction():
    redacted = redact_text("curl -H 'Authorization: Bearer abcdefghijklmnop'")
    assert "abcdefghijklmnop" not in redacted and "[REDACTED]" in redacted
    call = normalize_event(
        "tool/call",
        {
            "callId": "c1",
            "name": "bash",
            "arguments": {"command": "pytest -q token=sk-supersecret1234567890abcdef"},
        },
        seq=2,
        run_id="r1",
    )
    assert call["type"] == "tool_call" and call["call_id"] == "c1"
    assert "sk-supersecret" not in call["summary"]
    assert call["seq"] == 2 and call["run_id"] == "r1"

    result = normalize_event(
        "tool/result",
        {"callId": "c1", "name": "bash", "result": "failed " + "x" * 500, "isError": True},
        seq=3,
    )
    assert result["type"] == "tool_result" and result["status"] == "error"
    assert result["chars"] > 160 and len(result["summary"]) <= 161

    approval = normalize_event(
        "interaction/request",
        {
            "interaction_id": "i1",
            "kind": "approval",
            "payload": {
                "toolName": "bash",
                "details": {"name": "bash", "summary": "运行 pytest"},
            },
        },
        seq=4,
    )
    assert approval["type"] == "interaction" and approval["kind"] == "approval"
    assert approval["human_action"].startswith("批准执行 bash")
    assert {o["value"] for o in approval["options"]} == {"allowed-once", "rejected"}

    question = normalize_event(
        "interaction/request",
        {
            "interaction_id": "i2",
            "kind": "question",
            "payload": {
                "questions": [
                    {"question": "用哪个分支？", "options": [{"label": "main", "value": "main"}]}
                ]
            },
        },
    )
    assert question["human_action"] == "用哪个分支？"
    assert question["options"] == [{"label": "main", "value": "main"}]

    closed = normalize_event("interaction/answered", {"interaction_id": "i1", "kind": "approval"})
    assert closed == {
        "type": "interaction_closed",
        "interaction_id": "i1",
        "kind": "approval",
        "status": "answered",
        "seq": None,
        "run_id": None,
    }

    message = normalize_event(
        "assistant/message",
        {"text": "完成", "usage": {"input_tokens": 10}, "model": "m1"},
        seq=5,
    )
    assert message["type"] == "message" and message["text"] == "完成"
    assert message["usage"] == {"input_tokens": 10} and message["model"] == "m1"

    err = normalize_event("ametrine/error", {"message": "token=ghp_abcdefghijklmnopqrstuvwxyz1234567890"})
    assert err["type"] == "error" and "ghp_" not in err["message"]
    assert normalize_event("turn/end", {}) is None


def test_agent_runtime_facade_delegates_and_handles_bad_results():
    user = SimpleNamespace(id=1)

    class FakeSupervisor:
        def __init__(self):
            self.calls = []
            self.fail = False

        async def start_turn(self, user, session_id, prompt, attachments, *, mode, context_refs, context_text):
            self.calls.append(("start", session_id, prompt, mode, context_refs, context_text))
            if self.fail:
                raise RuntimeError("runtime down")
            return {"run_id": "run-1", "session_id": session_id, "queued": False}

        async def respond_interaction(self, user, session_id, interaction_id, response):
            self.calls.append(("respond", session_id, interaction_id, response))
            return {"ok": True}

        async def cancel_session(self, user, session_id):
            self.calls.append(("cancel", session_id))
            return {"ok": True}

        async def status(self):
            return {"ready": True}

    fake = FakeSupervisor()
    runtime = AgentRuntime(supervisor=fake)

    async def run():
        out = await runtime.start_turn(
            user, "s1", "hello", None, mode="queue", context_refs=[{"type": "not"}], context_text="ctx"
        )
        assert out == {"run_id": "run-1", "session_id": "s1", "queued": False}
        assert fake.calls[0] == ("start", "s1", "hello", "queue", [{"type": "not"}], "ctx")

        resp = await runtime.respond_interaction(user, "s1", "i1", {"outcome": "allowed-once"})
        assert resp == {"ok": True}
        assert fake.calls[1] == ("respond", "s1", "i1", {"outcome": "allowed-once"})
        assert await runtime.cancel_session(user, "s1") == {"ok": True}
        assert fake.calls[2] == ("cancel", "s1")
        assert await runtime.status() == {"ready": True}

        fake.fail = True
        with pytest.raises(RuntimeError, match="runtime down"):
            await runtime.start_turn(user, "s1", "again")

        class BadSupervisor(FakeSupervisor):
            async def start_turn(self, *args, **kwargs):
                return {"queued": True}

        with pytest.raises(HTTPException) as busy:
            await AgentRuntime(supervisor=BadSupervisor()).start_turn(user, "s1", "x")
        assert busy.value.status_code == 409

        class StatusSupervisor(FakeSupervisor):
            def __init__(self, status_dict):
                super().__init__()
                self.status_dict = status_dict

            async def ensure_profiles(self):
                return None

            async def status(self):
                return dict(self.status_dict)

        degraded_ready = AgentRuntime(
            supervisor=StatusSupervisor(
                {
                    "ready": True,
                    "build_bound": True,
                    "build_degraded": True,
                    "build_degraded_reason": "OpenCode Go degraded",
                }
            )
        )
        ready, warning = await degraded_ready.readiness(SimpleNamespace())
        assert ready is True and warning == "OpenCode Go degraded"

        unbound = AgentRuntime(
            supervisor=StatusSupervisor(
                {"ready": True, "build_bound": False, "build_degraded": False}
            )
        )
        ready, reason = await unbound.readiness(SimpleNamespace())
        assert ready is False and "未绑定" in reason

    asyncio.run(run())


def test_start_turn_cancels_queued_input_when_agent_busy(monkeypatch, tmp_path):
    async def run(factory):
        async with factory() as db:
            db.add(Role(id=1, name="user"))
            await db.flush()
            owner = User(name=f"q-{uuid.uuid4().hex[:6]}", password="x", role_id=1, is_active=True, token_version=0)
            db.add(owner)
            await db.flush()
            ws = BuildWorkspace(
                user_id=owner.id, name="Repo", path=str(tmp_path), root_path=str(tmp_path),
                slug=f"q-{uuid.uuid4().hex[:5]}", capabilities={},
            )
            db.add(ws)
            await db.flush()
            session = BuildSession(workspace_id=ws.id, user_id=owner.id, title="agent", status="running")
            db.add(session)
            await db.flush()
            queued = BuildInput(
                session_id=session.id, text="queued", mode="queue", status="pending", meta={}
            )
            db.add(queued)
            await db.commit()
            await db.refresh(owner)
            await db.refresh(queued)
            ids = {"owner": owner.id, "session": session.id, "input": queued.id}

        class BusySupervisor:
            async def start_turn(self, *args, **kwargs):
                return {
                    "session_id": str(ids["session"]),
                    "run_id": None,
                    "queued": True,
                    "input_id": str(ids["input"]),
                    "mode": "queue",
                }

        async with factory() as db:
            owner = await db.get(User, ids["owner"])
            runtime = AgentRuntime(supervisor=BusySupervisor(), session_factory=factory)
            with pytest.raises(HTTPException) as busy:
                await runtime.start_turn(owner, str(ids["session"]), "next")
            assert busy.value.status_code == 409
        async with factory() as db:
            row = await db.get(BuildInput, ids["input"])
            assert row.status == "cancelled"
            assert row.error == "agent_busy"
            assert row.finished_at is not None

    _with_db(monkeypatch, run)


def test_hidden_sessions_filtered_from_build_list_and_owner_only(monkeypatch, tmp_path):
    async def run(factory):
        async with factory() as db:
            db.add(Role(id=1, name="user"))
            await db.flush()
            owner = User(name=f"o-{uuid.uuid4().hex[:6]}", password="x", role_id=1, is_active=True, token_version=0)
            other = User(name=f"t-{uuid.uuid4().hex[:6]}", password="x", role_id=1, is_active=True, token_version=0)
            db.add_all([owner, other])
            await db.flush()
            ws = BuildWorkspace(
                user_id=owner.id,
                name="Repo",
                path=str(tmp_path),
                root_path=str(tmp_path),
                slug=f"r-{uuid.uuid4().hex[:6]}",
                capabilities={},
            )
            db.add(ws)
            await db.flush()
            visible = BuildSession(
                workspace_id=ws.id, user_id=owner.id, title="visible", kind="build", status="idle"
            )
            hidden = BuildSession(
                workspace_id=ws.id,
                user_id=owner.id,
                title="amy hidden",
                kind="build",
                status="idle",
                meta={"surface": "amy", "conversation_id": "c1"},
            )
            db.add_all([visible, hidden])
            await db.commit()
            ids = {"owner": owner.id, "other": other.id, "ws": ws.id, "visible": visible.id, "hidden": hidden.id}

        async with factory() as db:
            owner = await db.get(User, ids["owner"])
            other = await db.get(User, ids["other"])
            svc = BuildService(db)
            listed = await svc.list_sessions(owner, limit=50)
            assert [item["id"] for item in listed["items"]] == [str(ids["visible"])]
            assert listed["total"] == 1
            # owner 仍可按 id 取隐藏会话详情（用于 Amy 线程/调试）
            detail = await svc.get_session(owner, str(ids["hidden"]))
            assert detail.id == ids["hidden"]
            runtime = AgentRuntime()
            owner_session = await runtime.load_session_for_user(db, owner, str(ids["hidden"]))
            assert owner_session.id == ids["hidden"]
            with pytest.raises(HTTPException) as hidden_denied:
                await runtime.load_session_for_user(db, owner, str(ids["hidden"]), allow_hidden=False)
            assert hidden_denied.value.status_code == 404
            with pytest.raises(HTTPException) as other_denied:
                await runtime.load_session_for_user(db, other, str(ids["hidden"]))
            assert other_denied.value.status_code == 404

    _with_db(monkeypatch, run)


def test_iter_run_events_streams_tokens_events_and_timeout(monkeypatch, tmp_path):
    async def run(factory):
        async with factory() as db:
            db.add(Role(id=1, name="user"))
            await db.flush()
            owner = User(name=f"o-{uuid.uuid4().hex[:6]}", password="x", role_id=1, is_active=True, token_version=0)
            db.add(owner)
            await db.flush()
            ws = BuildWorkspace(
                user_id=owner.id,
                name="Repo",
                path=str(tmp_path),
                root_path=str(tmp_path),
                slug=f"r-{uuid.uuid4().hex[:6]}",
                capabilities={},
            )
            db.add(ws)
            await db.flush()
            session = BuildSession(workspace_id=ws.id, user_id=owner.id, title="agent", status="running")
            db.add(session)
            await db.flush()
            run = BuildRun(session_id=session.id, status="running")
            db.add(run)
            await db.flush()
            db.add_all(
                [
                    BuildEvent(
                        session_id=session.id,
                        run_id=run.id,
                        seq=1,
                        type="tool/call",
                        payload={"data": {"callId": "c1", "name": "web_search", "arguments": {"query": "x"}}},
                    ),
                    BuildEvent(
                        session_id=session.id,
                        run_id=run.id,
                        seq=2,
                        type="interaction/request",
                        payload={
                            "data": {
                                "interaction_id": "i1",
                                "kind": "approval",
                                "payload": {"details": {"name": "bash", "summary": "run"}},
                            }
                        },
                    ),
                    BuildEvent(
                        session_id=session.id,
                        run_id=run.id,
                        seq=3,
                        type="assistant/message",
                        payload={"data": {"text": "done answer", "usage": {"input_tokens": 3}}},
                    ),
                ]
            )
            await db.commit()
            ids = {"session": session.id, "run": run.id}

        async with factory() as db:
            run_row = await db.get(BuildRun, ids["run"])
            run_row.status = "done"
            await db.commit()

        deltas = {"text": "do"}
        monkeypatch.setattr(live, "snapshot", lambda sid: deltas)
        runtime = AgentRuntime(session_factory=factory)
        events = [ev async for ev in runtime.iter_run_events(str(ids["session"]), str(ids["run"]), poll_interval=0.01)]
        types = [e["type"] for e in events]
        assert types == ["token", "tool_call", "interaction", "message", "done"]
        assert events[0]["text"] == "do"
        assert events[3]["text"] == "done answer"
        assert events[-1]["status"] == "done"

        # 超时收尾：run 仍在 running 时产出 error(timeout)+done(timeout)
        async with factory() as db:
            run_row = await db.get(BuildRun, ids["run"])
            run_row.status = "running"
            await db.commit()
        monkeypatch.setattr(live, "snapshot", lambda sid: {"text": ""})
        timed = [
            ev
            async for ev in runtime.iter_run_events(
                str(ids["session"]),
                str(ids["run"]),
                after_seq=3,
                poll_interval=0.01,
                timeout_seconds=0.02,
            )
        ]
        assert [e["type"] for e in timed] == ["error", "done"]
        assert timed[0]["code"] == "timeout" and timed[1]["status"] == "timeout"

        # max_turns 上限：按当前 run 的 step/start 计数，超限产出 error(max_turns)+done
        async with factory() as db:
            run2 = BuildRun(session_id=ids["session"], status="running")
            db.add(run2)
            await db.flush()
            for idx in range(3):
                db.add(
                    BuildEvent(
                        session_id=ids["session"],
                        run_id=run2.id,
                        seq=10 + idx,
                        type="step/start",
                        payload={"data": {}},
                    )
                )
            await db.commit()
            run2_id = run2.id
        limited = [
            ev
            async for ev in runtime.iter_run_events(
                str(ids["session"]), str(run2_id), poll_interval=0.01, max_turns=2
            )
        ]
        assert [e["type"] for e in limited] == ["error", "done"]
        assert limited[0]["code"] == "max_turns" and limited[1]["status"] == "max_turns"

    _with_db(monkeypatch, run)
