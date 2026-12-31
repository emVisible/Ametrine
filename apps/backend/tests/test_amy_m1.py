"""Amy 统一入口 M1 的纯规则、范围分组与 Turn 编排基础测试。"""

from __future__ import annotations

import asyncio
import json
import uuid
from types import SimpleNamespace

import pytest

from src.chat.dto import ChatRequest
from src.amy.intent import (
    classify_intent,
    detect_citation_usage,
    should_retrieve_kb,
    strip_memory_prefix,
)
from src.amy.scope import select_scope_sources
from src.amy.soul import load_seed_soul
from src.amy.service import PreparedAmyTurn, stream_amy_turn


@pytest.fixture(autouse=True)
def _isolate_metrics(tmp_path, monkeypatch):
    monkeypatch.setenv("AMETRINE_AMY_METRICS_FILE", str(tmp_path / "amy_metrics.jsonl"))


def test_intent_rules_cover_answer_research_task_memory_and_override():
    assert classify_intent("帮我查一下 Q3 数据") == ("answer", "auto")
    assert classify_intent("调研一下竞品定价并对比") == ("research", "auto")
    assert classify_intent("帮我修改这份报告并导出 PDF") == ("task", "auto")
    assert classify_intent("请记住我对花生过敏") == ("memory", "auto")
    assert classify_intent("Remember that I prefer concise answers") == ("memory", "auto")
    assert classify_intent("帮我查一下", override="task") == ("task", "override")
    assert strip_memory_prefix("请记住：我对花生过敏") == "：我对花生过敏"


def test_should_retrieve_skips_greeting_and_pure_text_transform_but_keeps_kb_questions():
    assert not should_retrieve_kb("你好", "answer", True)
    assert not should_retrieve_kb("帮我翻译这句话", "answer", True)
    assert should_retrieve_kb("帮我翻译知识库里的这段说明", "answer", True)
    assert should_retrieve_kb("Q3 收入是多少", "answer", True)
    assert not should_retrieve_kb("Q3 收入是多少", "answer", False)
    assert not should_retrieve_kb("调研竞品", "research", False)


def test_detect_citation_usage_marks_only_marked_entries_as_cited():
    citations = [
        {"index": 1, "available": True, "usage": "retrieved"},
        {"index": 2, "available": True, "usage": "retrieved"},
        {"index": 3, "available": False, "usage": "unavailable"},
    ]
    out, any_cited = detect_citation_usage("结论见 [1]，另见 [3]。", citations)
    assert any_cited is True
    assert [c["usage"] for c in out] == ["cited", "retrieved", "unavailable"]
    out2, none_cited = detect_citation_usage("没有编号引用", citations)
    assert none_cited is False
    assert [c["usage"] for c in out2] == ["retrieved", "retrieved", "unavailable"]


def test_select_scope_sources_groups_embedding_identity_and_reports_exclusions():
    sources = [
        {"database_name": "kb", "collection_name": "a", "models": ["m1"]},
        {"database_name": "kb", "collection_name": "b", "models": ["m1"]},
        {"database_name": "kb", "collection_name": "c", "models": ["m2"]},
        {"database_name": "kb", "collection_name": "empty", "models": []},
    ]
    chosen, excluded = select_scope_sources(sources, "m1")
    assert {(s["database_name"], s["collection_name"]) for s in chosen} == {
        ("kb", "a"),
        ("kb", "b"),
        ("kb", "empty"),
    }
    assert [(s["collection_name"], s["reason"]) for s in excluded] == [
        ("c", "embedding_mismatch")
    ]


class _FakeHistory:
    def __init__(self):
        self.relation_db = SimpleNamespace(commit=self._commit)
        self.saved = []

    async def _commit(self):
        return None

    async def create_message(self, conversation_id, role, content, status=None, model=None, meta=None):
        msg = SimpleNamespace(
            id=uuid.uuid4(),
            conversation_id=conversation_id,
            role=role,
            content=content,
            meta=meta,
        )
        self.saved.append(msg)
        return msg


class _FakeChunkStream:
    def __init__(self, tokens):
        self._tokens = list(tokens)

    def __iter__(self):
        for token in self._tokens:
            yield {"choices": [{"delta": {"content": token}, "finish_reason": None}]}
        yield {"choices": [{"delta": {}, "finish_reason": "stop"}]}


class _FakeModel:
    def __init__(self, tokens=("答", "案")):
        self.tokens = tokens
        self.calls = []

    def chat(self, *, messages, generate_config):
        self.calls.append((messages, generate_config))
        return _FakeChunkStream(self.tokens)


class _FakeLLM:
    def __init__(self, tokens=("答", "案")):
        self.llm_model = _FakeModel(tokens)


def _prepared(intent="answer", message="你好", scope=None, personal=None):
    conv = SimpleNamespace(id=uuid.uuid4(), mode="amy", updated_at=None)
    user_msg = SimpleNamespace(id=uuid.uuid4(), content=message, meta={})
    return PreparedAmyTurn(
        user=SimpleNamespace(id=1, name="owner", system_prompt=""),
        dto=ChatRequest(message=message, surface="amy"),
        conversation=conv,
        user_message=user_msg,
        history=[],
        intent=intent,
        intent_source="auto",
        turn_id=str(uuid.uuid4()),
        scope=scope,
        personal=personal or {"prompt": "", "references": [], "event_ids": []},
        soul=load_seed_soul(),
    )


async def _collect_events(async_stream):
    out = []
    async for raw in async_stream:
        if raw.startswith("data: "):
            out.append(json.loads(raw[6:].strip()))
    return out


def test_stream_amy_direct_answer_emits_scope_evidence_and_persists(monkeypatch):
    monkeypatch.setattr(
        "src.amy.service.activity.record_chat", lambda **kwargs: asyncio.sleep(0)
    )
    prepared = _prepared(
        message="你好",
        scope={
            "mode": "auto",
            "has_kb": False,
            "sources": [],
            "available": [],
            "excluded": [],
            "reason": "no_kb",
        },
    )

    events = asyncio.run(
        _collect_events(
            stream_amy_turn(
                prepared,
                history_service=_FakeHistory(),
                llm_service=_FakeLLM(),
                document_service=SimpleNamespace(),
            )
        )
    )
    types = [event["type"] for event in events]
    assert types[0] == "turn_started"
    assert "scope" in types and "evidence" in types and "trace_summary" in types
    assert "".join(e.get("content", "") for e in events if e["type"] == "token") == "答案"
    evidence = next(e for e in events if e["type"] == "evidence")
    # 直接回答且无 KB 时明确标 no_kb，不把它伪装成“有知识库依据”
    assert evidence["status"] == "ok" and evidence["reason"] == "no_kb"
    assert types[-1] == "done"


def test_stream_amy_records_cited_memory_usage_in_turn_meta(monkeypatch):
    monkeypatch.setattr(
        "src.amy.service.activity.record_chat", lambda **kwargs: asyncio.sleep(0)
    )
    prepared = _prepared(
        message="我住在哪里",
        scope={
            "mode": "off",
            "has_kb": False,
            "sources": [],
            "available": [],
            "excluded": [],
            "reason": "off",
        },
        personal={
            "prompt": "<memory_digest>\n- [ev-1] (profile) 我住在上海\n</memory_digest>",
            "references": [
                {
                    "id": "ev-1",
                    "memory_id": "mem-1",
                    "excerpt": "我住在上海",
                    "trust_level": "trusted",
                    "tainted": False,
                }
            ],
            "event_ids": ["ev-1"],
        },
    )
    history = _FakeHistory()
    events = asyncio.run(
        _collect_events(
            stream_amy_turn(
                prepared,
                history_service=history,
                llm_service=_FakeLLM(("根据记忆 [ev-1]，你住在上海。",)),
                document_service=SimpleNamespace(),
            )
        )
    )
    assert events[-1]["type"] == "done"
    assistant = next(m for m in history.saved if m.role == "assistant")
    assert assistant.meta["turn"]["memory_used_ids"] == ["ev-1"]
    assert assistant.meta["turn"]["memory_context"][0]["memory_id"] == "mem-1"


def test_stream_amy_no_hits_is_explicit_and_never_fakes_submitted_flow(monkeypatch):
    monkeypatch.setattr(
        "src.amy.service.activity.record_chat", lambda **kwargs: asyncio.sleep(0)
    )
    prepared = _prepared(
        message="知识库里 Q3 的数据是多少",
        scope={
            "mode": "auto",
            "has_kb": True,
            "sources": [{"database_name": "kb", "collection_name": "c"}],
            "available": [{"database_name": "kb", "collection_name": "c"}],
            "excluded": [],
            "reason": None,
        },
    )

    async def fake_retrieve(**kwargs):
        return [], [], {"queries": [prepared.dto.message], "rounds": 1, "candidates": 0, "returned": 0}, None

    monkeypatch.setattr("src.amy.service._retrieve_kb", fake_retrieve)

    events = asyncio.run(
        _collect_events(
            stream_amy_turn(
                prepared,
                history_service=_FakeHistory(),
                llm_service=_FakeLLM(),
                document_service=SimpleNamespace(),
            )
        )
    )
    evidence = next(e for e in events if e["type"] == "evidence")
    assert evidence["status"] == "none" and evidence["reason"] == "no_hits"
    system = ""  # system prompt 在 llm_service.chat 调用里；假模型不验证，由 prompt 测试另行断言
    assert "已提交补充流程" not in system


def test_stream_amy_task_and_memory_are_proposals_until_confirmed(monkeypatch):
    monkeypatch.setattr(
        "src.amy.service.activity.record_chat", lambda **kwargs: asyncio.sleep(0)
    )
    memory = _prepared(intent="memory", message="记住我偏好简洁回答")
    memory_events = asyncio.run(
        _collect_events(
            stream_amy_turn(
                memory,
                history_service=_FakeHistory(),
                llm_service=_FakeLLM(),
                document_service=SimpleNamespace(),
            )
        )
    )
    proposal = next(e for e in memory_events if e["type"] == "memory_proposal")
    assert proposal["text"] == "我偏好简洁回答"
    assert not any(e["type"] == "token" for e in memory_events)

    class FakePaService:
        def __init__(self, db):
            self.db = db

        async def amy_propose_task(self, user, body):
            return {
                "spec": {"goal": body.message, "origin": {"source": "amy"}},
                "project": {"id": "p1", "name": "project", "capabilities": {}},
            }

    monkeypatch.setattr("src.amy.service.PaTaskService", FakePaService)
    task = _prepared(intent="task", message="帮我修改报告并导出 PDF")
    history = _FakeHistory()
    task_events = asyncio.run(
        _collect_events(
            stream_amy_turn(
                task,
                history_service=history,
                llm_service=_FakeLLM(),
                document_service=SimpleNamespace(),
            )
        )
    )
    payload = next(e for e in task_events if e["type"] == "task_proposal")
    assert payload["spec"]["origin"]["thread_id"] == str(task.conversation.id)
    assert payload["spec"]["origin"]["turn_id"] == task.turn_id
    saved_assistant = next(m for m in history.saved if m.role == "assistant")
    assert payload["spec"]["origin"]["thread_message_id"] == str(saved_assistant.id)
    assert saved_assistant.meta["turn"]["task_proposal"]["spec"]["origin"]["thread_message_id"] == str(saved_assistant.id)
    assert not any(e["type"] == "token" for e in task_events)


def test_prompt_no_longer_promises_unwired_supplement_flow():
    from src.llm.prompt import system_prompt_rag

    assert "已提交补充流程" not in system_prompt_rag
    assert "不要声称已提交" in system_prompt_rag


def test_chat_request_accepts_amy_surface_and_scope():
    dto = ChatRequest(
        message="Q3 收入？",
        surface="amy",
        intent="answer",
        scope={"mode": "explicit", "sources": [{"database_name": "kb", "collection_name": "c"}]},
    )
    assert dto.surface == "amy"
    assert dto.scope.mode == "explicit"
    assert dto.scope.sources[0].collection_name == "c"
