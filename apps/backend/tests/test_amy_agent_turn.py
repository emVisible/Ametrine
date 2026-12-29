"""M2：Amy 走 dsh agent 的流式桥、落库、审批闭环、配置策略与显式降级。"""

from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.agent.policy import (
    AgentBudgets,
    AgentPolicy,
    AgentPolicyPatch,
    ToolGroupPolicy,
    apply_policy_patch,
)
from src.amy import agent_runtime as amy_agent
from src.amy import service as amy_service
from src.amy.agent_runtime import answer_amy_interaction
from src.amy.service import PreparedAmyTurn, prepare_amy_turn, stream_amy_turn
from src.amy.soul import load_seed_soul
from src.amy.soul_service import AmySoulService
from src.build import controller as build_controller
from src.build import gateway
from src.build import service as build_service_module
from src.chat.dto import ChatRequest
from src.chat.history import ChatHistoryService
from src.config import postgre_addr
from src.models import (
    AgentSetting,
    Base,
    BuildInteraction,
    BuildSession,
    BuildWorkspace,
    Conversation,
    Message,
    PaAttention,
    PaProjectLog,
    PaTask,
    Role,
    User,
)
from src.pa import project_state
from src.pa.controller import pa_tool_task_report
from src.pa.dto import AttentionRespondIn, TaskReportIn
from starlette.requests import Request


async def _noop_async(**kwargs):
    return None


def _with_db(monkeypatch, callback):
    monkeypatch.setattr(build_service_module.activity, "record", _noop_async)
    schema = f"test_amy_agent_{uuid.uuid4().hex[:8]}"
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


class FakeSup:
    def __init__(self):
        self.reset_calls = []

    async def reset_session_runtime(self, sid):
        self.reset_calls.append(str(sid))
        return True


class FakeRuntime:
    def __init__(self, events=None, *, ready=True, reason=""):
        self.events = list(events or [])
        self.ready = ready
        self.reason = reason
        self.sup = FakeSup()
        self.started = []
        self.cancelled = []
        self.responded = []
        self.event_calls = []

    def supervisor(self):
        return self.sup

    async def readiness(self, policy):
        return self.ready, self.reason

    async def start_turn(
        self, user, session_id, prompt, attachments=None, *, mode="queue",
        context_refs=None, context_text="",
    ):
        self.started.append(
            {
                "user_id": user.id,
                "session_id": str(session_id),
                "prompt": prompt,
                "attachments": attachments,
                "mode": mode,
                "context_text": context_text,
            }
        )
        return {"run_id": "run-fake-1", "session_id": str(session_id), "queued": False}

    async def iter_run_events(
        self, session_id, run_id, *, timeout_seconds=None, max_turns=None, **kwargs
    ):
        self.event_calls.append(
            {
                "session_id": str(session_id),
                "run_id": str(run_id),
                "timeout_seconds": timeout_seconds,
                "max_turns": max_turns,
            }
        )
        for event in self.events:
            yield dict(event)

    async def respond_interaction(self, user, session_id, interaction_id, response):
        self.responded.append(
            {
                "user_id": user.id,
                "session_id": str(session_id),
                "interaction_id": str(interaction_id),
                "response": response,
            }
        )
        return {"ok": True}

    async def cancel_session(self, user, session_id):
        self.cancelled.append(str(session_id))
        return {"ok": True}


class _Personal:
    def __init__(self, prompt="以下是账本原话：用户偏好简洁回答"):
        self.prompt = prompt

    async def context_for(self, user, companion_id=None):
        return {
            "prompt": self.prompt,
            "references": [{"id": "ev-1", "excerpt": "用户偏好简洁回答"}],
            "event_ids": ["ev-1"],
            "memory_ids": ["m-1"],
            "version": 3,
        }


def _events_from_sse(raw_stream):
    out = []
    for raw in raw_stream:
        if raw.startswith("data: "):
            out.append(json.loads(raw[6:].strip()))
    return out


async def _collect(agen):
    out = []
    async for raw in agen:
        if raw.startswith("data: "):
            out.append(json.loads(raw[6:].strip()))
    return out


async def _seed(factory, tmp_path: Path):
    role = Role(name="user")
    async with factory() as db:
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
        db.add(user)
        await db.commit()
        await db.refresh(user)
        workspace = BuildWorkspace(
            user_id=user.id,
            name="Alpha Repo",
            path=str(tmp_path),
            root_path=str(tmp_path),
            slug=f"alpha-{uuid.uuid4().hex[:5]}",
            capabilities={},
            meta={"managed": True},
        )
        db.add(workspace)
        await db.commit()
        await db.refresh(workspace)
        await AmySoulService(db).ensure_seed()
        return user, workspace


def test_agent_turn_streams_tools_interactions_persists_meta_and_skips_task_proposal(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("AMETRINE_AMY_METRICS_FILE", str(tmp_path / "metrics.jsonl"))
    recorded = {"chat": [], "extract": []}
    monkeypatch.setattr(
        amy_service.activity, "record_chat", lambda **kwargs: _record(recorded["chat"], kwargs)
    )

    async def fake_extract(history_service, pc, saved_message):
        recorded["extract"].append(str(saved_message.id))

    monkeypatch.setattr(amy_service, "_schedule_memory_extract", fake_extract)

    async def _run(factory):
        user, ws = await _seed(factory, tmp_path)
        async with factory() as db:
            db.add(
                AgentSetting(
                    id=1,
                    policy=AgentPolicy(
                        budgets=AgentBudgets(project_brief_chars=260, max_turns=5)
                    ).model_dump(mode="json"),
                )
            )
            await db.commit()
            history = ChatHistoryService(db)
            dto = ChatRequest(
                message="帮我修改 README 并跑测试",
                surface="amy",
                project_id=str(ws.id),
                attachments=[{"name": "note.txt", "kind": "text", "text": "附件内容"}],
            )
            from src.pa import project_service as pa_project_service

            captured_brief: dict[str, object] = {}
            original_context = pa_project_service.amy_project_context

            async def spy_context(*args, **kwargs):
                captured_brief.update(kwargs)
                return await original_context(*args, **kwargs)

            monkeypatch.setattr(pa_project_service, "amy_project_context", spy_context)
            pc = await prepare_amy_turn(
                user=user,
                dto=dto,
                history_service=history,
                perm_service=None,
                personal_service=_Personal(),
            )
            assert captured_brief.get("max_chars") == 260
            assert pc.agent_policy.budgets.max_turns == 5
            assert pc.intent == "answer" and pc.intent_source == "auto"
            assert pc.agent_mode == "agent" and pc.agent_policy is not None
            assert pc.agent_policy.permission == "workspace-write"
            runtime = FakeRuntime(
                [
                    {"type": "token", "text": "你"},
                    {"type": "token", "text": "好"},
                    {"type": "tool_call", "call_id": "c1", "name": "read", "summary": "read README", "args_chars": 12},
                    {"type": "tool_result", "call_id": "c1", "name": "read", "status": "ok", "summary": "完成", "chars": 30},
                    {
                        "type": "interaction",
                        "interaction_id": "i1",
                        "kind": "approval",
                        "human_action": "批准执行 bash：pytest",
                        "options": [
                            {"value": "allowed-once", "label": "允许一次"},
                            {"value": "rejected", "label": "拒绝"},
                        ],
                        "payload": {"details": {"name": "bash", "summary": "pytest"}},
                    },
                    {
                        "type": "message",
                        "text": "你好！",
                        "usage": {"input_tokens": 10, "output_tokens": 3},
                    },
                    {"type": "done", "status": "done"},
                ]
            )
            events = await _collect(
                stream_amy_turn(
                    pc,
                    history_service=history,
                    llm_service=object(),
                    document_service=SimpleNamespace(),
                    agent_runtime=runtime,
                )
            )
            types = [e["type"] for e in events]
            assert types[0] == "turn_started"
            assert "agent_mode" in types
            assert "task_proposal" not in types
            agent_evt = next(e for e in events if e["type"] == "agent_mode")
            assert agent_evt["mode"] == "agent"
            assert agent_evt["workspace_id"] == str(ws.id)
            assert agent_evt["permission"] == "workspace-write"
            tokens = "".join(e["content"] for e in events if e["type"] == "token")
            assert tokens == "你好！"
            assert [e["type"] for e in events].count("tool_call") == 1
            assert [e["type"] for e in events].count("tool_result") == 1
            interaction_evt = next(e for e in events if e["type"] == "interaction")
            assert interaction_evt["interaction_id"] == "i1"
            assert interaction_evt["kind"] == "approval"
            assert next(e for e in events if e["type"] == "usage")["usage"] == {
                "input_tokens": 10,
                "output_tokens": 3,
            }
            assert types[-1] == "done"

            # 绑定隐藏会话与上下文
            assert len(runtime.started) == 1
            started = runtime.started[0]
            assert started["prompt"] == "帮我修改 README 并跑测试"
            assert started["attachments"][0]["name"] == "note.txt"
            assert "<memory_evidence>" in started["context_text"]
            assert "用户偏好简洁回答" in started["context_text"]
            assert runtime.event_calls[0]["timeout_seconds"] == 900
            assert runtime.event_calls[0]["max_turns"] == 5
            sessions = (
                await db.execute(
                    select(BuildSession).where(BuildSession.meta["surface"].astext == "amy")
                )
            ).scalars().all()
            assert len(sessions) == 1
            hidden = sessions[0]
            assert str(hidden.id) == started["session_id"]
            assert int(hidden.user_id) == user.id
            assert hidden.workspace_id == ws.id
            await db.refresh(pc.conversation)
            assert (pc.conversation.meta or {})["agent_session_id"] == str(hidden.id)
            # Build 默认列表看不到
            listed = await build_service_module.BuildService(db).list_sessions(user, limit=10)
            assert str(hidden.id) not in {item["id"] for item in listed["items"]}

            # 助手消息与 turn meta
            messages = (
                await db.execute(
                    select(Message)
                    .where(Message.conversation_id == pc.conversation.id)
                    .order_by(Message.created_at.asc())
                )
            ).scalars().all()
            assert [m.role for m in messages][-2:] == ["user", "assistant"]
            assistant = messages[-1]
            assert assistant.content == "你好！"
            turn = assistant.meta["turn"]
            assert turn["agent_mode"] == "agent"
            assert turn["agent_model_degraded"] is False
            assert turn["agent_session_id"] == str(hidden.id)
            assert turn["agent_run_id"] == "run-fake-1"
            assert turn["agent_workspace_id"] == str(ws.id)
            assert turn["agent_permission"] == "workspace-write"
            assert turn["agent_usage"] == {"input_tokens": 10, "output_tokens": 3}
            assert [item["type"] for item in turn["agent_tool_summary"]] == [
                "tool_call",
                "tool_result",
            ]
            assert turn["agent_interactions"][0]["interaction_id"] == "i1"
            assert turn["status"] == "done" and turn["route"] == "agent"
            trace_blob = json.dumps(turn["agent_injection_trace"], ensure_ascii=False)
            assert "用户偏好简洁回答" not in trace_blob
            assert recorded["extract"] == [str(assistant.id)]
            assert recorded["chat"] and recorded["chat"][-1]["extra"]["agent_mode"] == "agent"

    _with_db(monkeypatch, _run)


async def _record(target, value):
    target.append(value)
    return None


def test_agent_degraded_build_warning_runs_and_disconnect_cancels_started_run(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("AMETRINE_AMY_METRICS_FILE", str(tmp_path / "metrics.jsonl"))
    monkeypatch.setattr(amy_service.activity, "record_chat", _noop_async)
    monkeypatch.setattr(amy_service, "_schedule_memory_extract", _noop_async)

    async def _run(factory):
        user, ws = await _seed(factory, tmp_path)
        async with factory() as db:
            history = ChatHistoryService(db)

            async def _empty_personal():
                return {"prompt": "", "references": [], "event_ids": []}

            async def _none():
                return None

            personal = SimpleNamespace(
                context_for=lambda *a, **k: _empty_personal(),
                tenant_id=lambda *a: _none(),
            )

            # degraded build（如 OpenCode Go）仍走 dsh，并显式标记模型降级
            pc = await prepare_amy_turn(
                user=user,
                dto=ChatRequest(
                    message="用工具看一下", surface="amy", project_id=str(ws.id),
                    memory_mode="off",
                ),
                history_service=history, perm_service=None, personal_service=personal,
            )
            runtime = FakeRuntime(
                [{"type": "message", "text": "好的"}, {"type": "done", "status": "done"}],
                ready=True,
                reason="OpenCode Go 对原生工具历史的兼容性不稳定",
            )
            events = await _collect(
                stream_amy_turn(
                    pc, history_service=history, llm_service=object(),
                    document_service=SimpleNamespace(), agent_runtime=runtime,
                )
            )
            mode_evt = next(e for e in events if e["type"] == "agent_mode")
            assert mode_evt["mode"] == "agent"
            assert mode_evt["model_degraded"] is True
            assert "OpenCode Go" in mode_evt["model_degraded_reason"]
            assert runtime.started, "degraded build should still run dsh agent"
            assistant = (
                await db.execute(
                    select(Message)
                    .where(Message.conversation_id == pc.conversation.id)
                    .order_by(Message.created_at.asc())
                )
            ).scalars().all()[-1]
            assert assistant.meta["turn"]["agent_model_degraded"] is True
            assert "OpenCode Go" in assistant.meta["turn"]["agent_model_degraded_reason"]

            # 客户端在 agent_run 后断开：已启动的 run 必须被取消，不留悬挂 dsh run
            pc2 = await prepare_amy_turn(
                user=user,
                dto=ChatRequest(
                    message="断开测试", surface="amy", project_id=str(ws.id),
                    memory_mode="off",
                ),
                history_service=history, perm_service=None, personal_service=personal,
            )
            runtime2 = FakeRuntime([{"type": "token", "text": "部分"}])
            agen = stream_amy_turn(
                pc2, history_service=history, llm_service=object(),
                document_service=SimpleNamespace(), agent_runtime=runtime2,
            )
            saw_run = False
            async for raw in agen:
                if not raw.startswith("data: "):
                    continue
                if json.loads(raw[6:].strip()).get("type") == "agent_run":
                    saw_run = True
                    break
            assert saw_run is True
            session_id = runtime2.started[0]["session_id"]
            await agen.aclose()
            assert runtime2.cancelled == [session_id]

    _with_db(monkeypatch, _run)


def test_agent_message_replace_emits_event_and_persists_final(monkeypatch, tmp_path):
    monkeypatch.setenv("AMETRINE_AMY_METRICS_FILE", str(tmp_path / "metrics.jsonl"))
    monkeypatch.setattr(amy_service.activity, "record_chat", _noop_async)
    monkeypatch.setattr(amy_service, "_schedule_memory_extract", _noop_async)

    async def _run(factory):
        user, ws = await _seed(factory, tmp_path)

        async def _empty_personal():
            return {"prompt": "", "references": [], "event_ids": []}

        async def _none():
            return None

        async with factory() as db:
            history = ChatHistoryService(db)
            personal = SimpleNamespace(
                context_for=lambda *a, **k: _empty_personal(),
                tenant_id=lambda *a: _none(),
            )
            pc = await prepare_amy_turn(
                user=user,
                dto=ChatRequest(
                    message="用工具看一下", surface="amy", project_id=str(ws.id),
                    memory_mode="off",
                ),
                history_service=history, perm_service=None, personal_service=personal,
            )
            runtime = FakeRuntime(
                [
                    {"type": "message", "text": "先快速验证一下"},
                    {"type": "tool_call", "call_id": "c1", "name": "bash", "summary": "ls"},
                    {
                        "type": "message",
                        "text": "先快速验证一下，再继续",
                    },
                    {"type": "message", "text": "现在可以了。"},
                    {"type": "done", "status": "done"},
                ]
            )
            events = await _collect(
                stream_amy_turn(
                    pc, history_service=history, llm_service=object(),
                    document_service=SimpleNamespace(), agent_runtime=runtime,
                )
            )
            tokens = [e for e in events if e["type"] == "token"]
            assert "".join(e["content"] for e in tokens) == "先快速验证一下，再继续"
            replaces = [e for e in events if e["type"] == "message_replace"]
            assert [e["content"] for e in replaces] == ["现在可以了。"]
            assert events[-1]["type"] == "done"
            rows = (
                await db.execute(
                    select(Message)
                    .where(Message.conversation_id == pc.conversation.id)
                    .order_by(Message.created_at.asc())
                )
            ).scalars().all()
            assert rows[-1].role == "assistant"
            assert rows[-1].content == "现在可以了。"

    _with_db(monkeypatch, _run)


def test_agent_binding_rollback_still_emits_structured_error(monkeypatch, tmp_path):
    monkeypatch.setenv("AMETRINE_AMY_METRICS_FILE", str(tmp_path / "metrics.jsonl"))
    recorded = []

    async def _record(**kwargs):
        recorded.append(kwargs)

    monkeypatch.setattr(amy_service.activity, "record_chat", _record)
    monkeypatch.setattr(amy_service, "_schedule_memory_extract", _noop_async)

    async def _run(factory):
        user, ws = await _seed(factory, tmp_path)
        uid = int(user.id)
        async with factory() as db:
            history = ChatHistoryService(db)

            async def _empty_personal():
                return {"prompt": "", "references": [], "event_ids": []}

            async def _none():
                return None

            personal = SimpleNamespace(
                context_for=lambda *a, **k: _empty_personal(),
                tenant_id=lambda *a: _none(),
            )
            pc = await prepare_amy_turn(
                user=user,
                dto=ChatRequest(
                    message="触发绑定失败", surface="amy", project_id=str(ws.id),
                    memory_mode="off",
                ),
                history_service=history, perm_service=None, personal_service=personal,
            )
            conversation_id = str(pc.conversation.id)

            async def _boom(db, user, conversation, **kwargs):
                await db.rollback()
                raise RuntimeError("binding failed")

            monkeypatch.setattr(amy_agent, "ensure_conversation_binding", _boom)
            runtime = FakeRuntime([{"type": "done"}])
            events = await _collect(
                stream_amy_turn(
                    pc, history_service=history, llm_service=object(),
                    document_service=SimpleNamespace(), agent_runtime=runtime,
                )
            )
            assert any(
                e["type"] == "error" and e["code"] == "stream_failed" for e in events
            )
            assert events[-1]["type"] == "done"
            assert events[-1]["conversation_id"] == conversation_id
            rows = (
                await db.execute(
                    select(Message)
                    .where(Message.conversation_id == conversation_id)
                    .order_by(Message.created_at.asc())
                )
            ).scalars().all()
            assert rows[-1].role == "assistant" and rows[-1].status == "failed"
            assert rows[-1].meta["turn"]["status"] == "failed"
            assert recorded and recorded[-1]["user"].id == uid
            assert recorded[-1]["conversation_id"] == conversation_id
            assert runtime.started == []

    _with_db(monkeypatch, _run)


def test_agent_cancel_and_error_paths_save_partial_and_cancel_runtime(monkeypatch, tmp_path):
    monkeypatch.setenv("AMETRINE_AMY_METRICS_FILE", str(tmp_path / "metrics.jsonl"))
    monkeypatch.setattr(amy_service.activity, "record_chat", _noop_async)
    monkeypatch.setattr(amy_service, "_schedule_memory_extract", _noop_async)

    async def _empty_personal():
        return {"prompt": "", "references": [], "event_ids": []}

    async def _none():
        return None

    async def _run(factory):
        user, ws = await _seed(factory, tmp_path)
        async with factory() as db:
            history = ChatHistoryService(db)
            # 取消路径
            pc = await prepare_amy_turn(
                user=user,
                dto=ChatRequest(message="取消这个任务", surface="amy", project_id=str(ws.id), memory_mode="off"),
                history_service=history, perm_service=None,
                personal_service=SimpleNamespace(context_for=lambda *a, **k: _empty_personal(), tenant_id=lambda *a: _none()),
            )
            runtime = FakeRuntime(
                [
                    {"type": "token", "text": "部分"},
                    {"type": "cancelled"},
                    {"type": "done", "status": "cancelled"},
                ]
            )
            events = await _collect(
                stream_amy_turn(
                    pc, history_service=history, llm_service=object(),
                    document_service=SimpleNamespace(), agent_runtime=runtime,
                )
            )
            assert any(e["type"] == "error" and e.get("code") == "cancelled" for e in events)
            assert events[-1]["type"] == "done"
            assert runtime.cancelled == []
            msgs = (
                await db.execute(
                    select(Message).where(Message.conversation_id == pc.conversation.id).order_by(Message.created_at.asc())
                )
            ).scalars().all()
            assert msgs[-1].content == "部分"
            assert msgs[-1].status == "failed"
            assert msgs[-1].meta["turn"]["status"] == "cancelled"

            # 错误路径：抛出异常前取消 runtime（避免悬挂），保存部分内容
            pc2 = await prepare_amy_turn(
                user=user,
                dto=ChatRequest(message="触发错误", surface="amy", project_id=str(ws.id), memory_mode="off"),
                history_service=history, perm_service=None,
                personal_service=SimpleNamespace(context_for=lambda *a, **k: _empty_personal(), tenant_id=lambda *a: _none()),
            )
            runtime2 = FakeRuntime(
                [
                    {"type": "token", "text": "半截"},
                    {"type": "error", "code": "agent_failed", "message": "模型挂了"},
                ]
            )
            events2 = await _collect(
                stream_amy_turn(
                    pc2, history_service=history, llm_service=object(),
                    document_service=SimpleNamespace(), agent_runtime=runtime2,
                )
            )
            assert any(e["type"] == "error" for e in events2)
            assert events2[-1]["type"] == "done"
            assert len(runtime2.cancelled) == 1
            msgs2 = (
                await db.execute(
                    select(Message).where(Message.conversation_id == pc2.conversation.id).order_by(Message.created_at.asc())
                )
            ).scalars().all()
            assert msgs2[-1].content == "半截"
            assert msgs2[-1].status == "failed"
            assert msgs2[-1].meta["turn"]["status"] == "failed"
            assert msgs2[-1].meta["turn"]["agent_session_id"]

    _with_db(monkeypatch, _run)


def _req(token: str) -> Request:
    return Request({"type": "http", "headers": [(b"authorization", f"Bearer {token}".encode())]})


def test_hidden_amy_session_bundle_tool_endpoints_and_scopes(monkeypatch, tmp_path):
    async def _run(factory):
        user, ws = await _seed(factory, tmp_path)
        async with factory() as db:
            other_role = user.role_id
            other = User(
                name=f"other-{uuid.uuid4().hex[:6]}",
                password="x",
                role_id=other_role,
                is_active=True,
                token_version=0,
                preferences={},
            )
            db.add(other)
            await db.commit()
            await db.refresh(other)
            ws_other = BuildWorkspace(
                user_id=other.id,
                name="Other",
                path=str(tmp_path / "other"),
                root_path=str(tmp_path / "other"),
                slug=f"other-{uuid.uuid4().hex[:5]}",
                capabilities={},
            )
            db.add(ws_other)
            await db.flush()
            conv = Conversation(
                id=uuid.uuid4(), title="agent", mode="amy", user_id=user.id, meta={}
            )
            db.add(conv)
            await db.flush()
            hidden = BuildSession(
                workspace_id=ws.id, user_id=user.id, title="Amy", kind="build", status="idle",
                meta={"surface": "amy", "conversation_id": str(conv.id)},
            )
            other_session = BuildSession(
                workspace_id=ws_other.id, user_id=other.id, title="Other", kind="build", status="idle"
            )
            db.add_all([hidden, other_session])
            await db.commit()
            await db.refresh(hidden)
            await db.refresh(other_session)

            grant = await gateway.issue_runtime_grant(
                db, user,
                session_id=str(hidden.id),
                workspace_id=str(ws.id),
                extra_scopes=("build:project", "pa:agent"),
            )
            # 项目工具：隐藏 Amy 会话可读项目状态、只能写决策候选
            state = await build_controller.build_project_state(_req(grant.token), "all", db)
            assert state["workspace"]["id"] == str(ws.id)
            assert state["session_id"] == str(hidden.id)
            note = await build_controller.build_project_update(
                build_controller.BuildProjectUpdateIn(kind="note", text="Amy 记了一条项目笔记"),
                _req(grant.token), db,
            )
            assert note["status"] == "applied"
            decision = await build_controller.build_project_update(
                build_controller.BuildProjectUpdateIn(kind="decision", text="Amy 提议一个决策"),
                _req(grant.token), db,
            )
            assert decision["status"] == "candidate"
            logs = (await db.execute(select(PaProjectLog).where(PaProjectLog.workspace_id == ws.id))).scalars().all()
            by_summary = {row.summary: row for row in logs}
            assert by_summary["Amy 记了一条项目笔记"].status == "applied"
            assert by_summary["Amy 提议一个决策"].status == "candidate"
            assert by_summary["Amy 记了一条项目笔记"].source.get("session_id") == str(hidden.id)
            # 无 build:project scope 403
            bare_grant = await gateway.issue_runtime_grant(
                db, user, session_id=str(hidden.id), workspace_id=str(ws.id)
            )
            with pytest.raises(HTTPException) as forbidden:
                await build_controller.build_project_state(_req(bare_grant.token), "all", db)
            assert forbidden.value.status_code == 403
            # 跨项目 workspace_id 与 session 不匹配 403
            mismatch = await gateway.issue_runtime_grant(
                db, user, session_id=str(hidden.id), workspace_id=str(ws_other.id),
                extra_scopes=("build:project",),
            )
            with pytest.raises(HTTPException) as cross_project:
                await build_controller.build_project_state(_req(mismatch.token), "all", db)
            assert cross_project.value.status_code == 403
            # 他人会话 token 只能看到自己的项目
            other_grant = await gateway.issue_runtime_grant(
                db, other, session_id=str(other_session.id), workspace_id=str(ws_other.id),
                extra_scopes=("build:project",),
            )
            other_state = await build_controller.build_project_state(_req(other_grant.token), "all", db)
            assert other_state["workspace"]["id"] == str(ws_other.id)

            # pa-task 工具：无活跃工作项明确 404；关联工作项后可用
            with pytest.raises(HTTPException) as no_task:
                await pa_tool_task_report(
                    TaskReportIn(state="progress", summary="进行中"),
                    _req(grant.token), db,
                )
            assert no_task.value.status_code == 404
            assert "没有活跃的 PA 任务" in str(no_task.value.detail)
            task = PaTask(
                user_id=user.id, title="Amy work", goal="g", stage="working",
                workspace_id=ws.id, session_id=hidden.id,
            )
            db.add(task)
            await db.commit()
            await db.refresh(task)
            out = await pa_tool_task_report(
                TaskReportIn(state="progress", summary="Amy 完成一半"),
                _req(grant.token), db,
            )
            assert out["ok"] is True
            # 无 pa:agent scope 的 token 调 pa-task 401
            with pytest.raises(HTTPException) as no_scope:
                await pa_tool_task_report(
                    TaskReportIn(state="progress", summary="x"),
                    _req(bare_grant.token), db,
                )
            assert no_scope.value.status_code == 401

    _with_db(monkeypatch, _run)


def test_amy_interaction_answer_validates_owner_and_normalizes(monkeypatch, tmp_path):
    async def _run(factory):
        user, ws = await _seed(factory, tmp_path)
        async with factory() as db:
            other = User(
                name=f"other-{uuid.uuid4().hex[:6]}",
                password="x",
                role_id=user.role_id,
                is_active=True,
                token_version=0,
                preferences={},
            )
            db.add(other)
            await db.flush()
            conv = Conversation(
                id=uuid.uuid4(), title="t", mode="amy", user_id=user.id,
                meta={"agent_session_id": "pending"},
            )
            db.add(conv)
            await db.flush()
            session = BuildSession(
                workspace_id=ws.id, user_id=user.id, title="Amy", kind="build", status="waiting",
                meta={"surface": "amy", "conversation_id": str(conv.id)},
            )
            db.add(session)
            await db.flush()
            conv.meta = {**(conv.meta or {}), "agent_session_id": str(session.id)}
            approval = BuildInteraction(
                session_id=session.id,
                kind="approval",
                request_id="req-1",
                payload={"toolName": "bash", "details": {"name": "bash", "summary": "pytest"}},
                status="pending",
            )
            question = BuildInteraction(
                session_id=session.id,
                kind="question",
                request_id="req-2",
                payload={"questions": [{"id": "q1", "question": "哪个分支？", "options": [{"label": "main", "value": "main"}]}]},
                status="pending",
            )
            db.add_all([approval, question])
            await db.commit()
            await db.refresh(approval)
            await db.refresh(question)
            await db.refresh(other)

            runtime = FakeRuntime()
            out = await answer_amy_interaction(
                db, user, str(approval.id), AttentionRespondIn(outcome="allowed-once"), runtime=runtime
            )
            assert out["ok"] is True and out["response"] == {"outcome": "allowed-once"}
            assert runtime.responded[-1]["session_id"] == str(session.id)
            assert runtime.responded[-1]["interaction_id"] == str(approval.id)

            out_q = await answer_amy_interaction(
                db, user, str(question.id), AttentionRespondIn(option="main"), runtime=runtime
            )
            assert out_q["response"] == {"answers": [{"id": "q1", "selected": ["main"]}]}
            out_q2 = await answer_amy_interaction(
                db, user, str(question.id), AttentionRespondIn(answer="feature-x"), runtime=runtime
            )
            assert out_q2["response"] == {
                "answers": [{"id": "q1", "selected": [], "custom": "feature-x"}]
            }
            # 非本人 404
            with pytest.raises(HTTPException) as denied:
                await answer_amy_interaction(
                    db, other, str(approval.id), AttentionRespondIn(outcome="allowed-once"), runtime=runtime
                )
            assert denied.value.status_code == 404
            # 已处理 409
            approval.status = "answered"
            await db.commit()
            with pytest.raises(HTTPException) as conflict:
                await answer_amy_interaction(
                    db, user, str(approval.id), AttentionRespondIn(outcome="rejected"), runtime=runtime
                )
            assert conflict.value.status_code == 409
            # 非法审批值 422
            approval.status = "pending"
            await db.commit()
            with pytest.raises(HTTPException) as invalid:
                await answer_amy_interaction(
                    db, user, str(approval.id), AttentionRespondIn(outcome="yes"), runtime=runtime
                )
            assert invalid.value.status_code == 422

    _with_db(monkeypatch, _run)


# ── 轻量 chat-only / degraded 路径（不需要真实 DB） ─────────────────────

class _LiteHistory:
    def __init__(self):
        self.relation_db = SimpleNamespace(commit=self._commit)
        self.saved = []

    async def _commit(self):
        return None

    async def create_message(self, conversation_id, role, content, status=None, model=None, meta=None):
        msg = SimpleNamespace(
            id=uuid.uuid4(), conversation_id=conversation_id, role=role,
            content=content, status=status, meta=meta,
        )
        self.saved.append(msg)
        return msg


class _ChunkStream:
    def __init__(self, tokens):
        self._tokens = list(tokens)

    def __iter__(self):
        for token in self._tokens:
            yield {"choices": [{"delta": {"content": token}, "finish_reason": None}]}
        yield {"choices": [{"delta": {}, "finish_reason": "stop"}]}


class _LiteLLM:
    def __init__(self, tokens=("纯", "文本")):
        self.llm_model = SimpleNamespace(
            chat=lambda *, messages, generate_config: _ChunkStream(tokens)
        )


def _lite_prepared(*, agent_mode, policy):
    conv = SimpleNamespace(id=uuid.uuid4(), mode="amy", updated_at=None)
    user_msg = SimpleNamespace(id=uuid.uuid4(), content="你好", meta={})
    return PreparedAmyTurn(
        user=SimpleNamespace(id=1, name="owner", system_prompt="", preferences={}, tenant_id=None),
        dto=ChatRequest(message="你好", surface="amy"),
        conversation=conv,
        user_message=user_msg,
        history=[],
        intent="answer",
        intent_source="auto",
        turn_id=str(uuid.uuid4()),
        scope={"mode": "off", "has_kb": False, "sources": [], "available": [], "excluded": [], "reason": "off"},
        personal={"prompt": "", "references": [], "event_ids": []},
        soul=load_seed_soul(),
        memory_mode="off",
        agent_mode=agent_mode,
        agent_policy=policy,
        agent_policy_source="admin",
    )


def test_chat_only_and_degraded_and_strict_error_modes(monkeypatch, tmp_path):
    monkeypatch.setenv("AMETRINE_AMY_METRICS_FILE", str(tmp_path / "metrics.jsonl"))
    monkeypatch.setattr(amy_service.activity, "record_chat", _noop_async)
    monkeypatch.setattr(amy_service, "_schedule_memory_extract", _noop_async)

    async def _run(agen):
        out = []
        async for raw in agen:
            out.append(json.loads(raw[6:].strip()))
        return out

    # 显式 chat-only：不接 runtime，标记 chat_only
    history = _LiteHistory()
    pc = _lite_prepared(agent_mode="chat", policy=AgentPolicy(mode="chat"))
    events = asyncio.run(
        _run(
            stream_amy_turn(
                pc, history_service=history, llm_service=_LiteLLM(), document_service=SimpleNamespace()
            )
        )
    )
    assert any(e["type"] == "agent_mode" and e["mode"] == "chat_only" for e in events)
    assert "".join(e["content"] for e in events if e["type"] == "token") == "纯文本"
    assert history.saved[-1].meta["turn"]["agent_mode"] == "chat_only"

    # 降级：显式 degraded + reason，仍能回答
    history2 = _LiteHistory()
    pc2 = _lite_prepared(agent_mode="agent", policy=AgentPolicy(mode="agent"))
    runtime = FakeRuntime(ready=False, reason="build 模型未绑定（请在模型推理中绑定 build 角色）")
    events2 = asyncio.run(
        _run(
            stream_amy_turn(
                pc2, history_service=history2, llm_service=_LiteLLM(("降", "级")),
                document_service=SimpleNamespace(), agent_runtime=runtime,
            )
        )
    )
    mode_evt = next(e for e in events2 if e["type"] == "agent_mode")
    assert mode_evt["mode"] == "degraded" and "build 模型未绑定" in mode_evt["reason"]
    assert "".join(e["content"] for e in events2 if e["type"] == "token") == "降级"
    assert runtime.started == []
    turn = history2.saved[-1].meta["turn"]
    assert turn["agent_mode"] == "degraded" and "build 模型未绑定" in turn["agent_reason"]

    # strict error：不静默退回纯文本
    history3 = _LiteHistory()
    strict_policy = apply_policy_patch(
        AgentPolicy(mode="agent"), AgentPolicyPatch(fallback_on_unavailable="error")
    )
    pc3 = _lite_prepared(agent_mode="agent", policy=strict_policy)
    events3 = asyncio.run(
        _run(
            stream_amy_turn(
                pc3, history_service=history3, llm_service=_LiteLLM(("不", "该", "出现")),
                document_service=SimpleNamespace(), agent_runtime=runtime,
            )
        )
    )
    err = next(e for e in events3 if e["type"] == "error")
    assert err["code"] == "service_unavailable"
    assert not any(e["type"] == "token" for e in events3)
    assert events3[-1]["type"] == "done"
    assert history3.saved[-1].meta["turn"]["status"] == "failed"
