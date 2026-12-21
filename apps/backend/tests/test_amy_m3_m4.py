"""Amy M3/M4：任务关联、结构化状态、指标与消息回写。"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException

from src.chat.dto import ChatRequest
from src.amy.metrics import record_metric, summarize_metrics
from src.amy.soul import load_seed_soul
from src.amy.service import PreparedAmyTurn, stream_amy_turn
from src.amy.task_link import link_task_to_amy_message
from src.models import Conversation, Message


def _events(async_stream):
    async def run():
        out = []
        async for raw in async_stream:
            if raw.startswith("data: "):
                out.append(json.loads(raw[6:].strip()))
        return out

    return asyncio.run(run())


class _History:
    def __init__(self):
        self.relation_db = SimpleNamespace(commit=self._commit)
        self.saved = []

    async def _commit(self):
        return None

    async def create_message(self, conversation_id, role, content, status=None, model=None, meta=None):
        msg = SimpleNamespace(id=uuid4(), conversation_id=conversation_id, role=role, content=content, meta=meta)
        self.saved.append(msg)
        return msg


class _Model:
    def __init__(self, fail=False):
        self.fail = fail

    def chat(self, **kwargs):
        if self.fail:
            raise RuntimeError("model down")
        return iter([{"choices": [{"delta": {"content": "好"}, "finish_reason": "stop"}]}])


class _LLM:
    def __init__(self, fail=False):
        self.llm_model = _Model(fail=fail)


def _prepared(intent="answer", message="知识库里 Q3 是多少", scope=None):
    return PreparedAmyTurn(
        user=SimpleNamespace(id=7, name="owner", tenant_id=1, system_prompt=""),
        dto=ChatRequest(message=message, surface="amy"),
        conversation=SimpleNamespace(id=uuid4(), mode="amy", updated_at=None),
        user_message=SimpleNamespace(id=uuid4(), content=message, meta={}),
        history=[],
        intent=intent,
        intent_source="auto",
        turn_id=str(uuid4()),
        scope=scope
        or {
            "mode": "auto",
            "has_kb": True,
            "sources": [{"database_name": "kb", "collection_name": "c"}],
            "available": [{"database_name": "kb", "collection_name": "c"}],
            "excluded": [],
            "reason": None,
        },
        personal={"prompt": "", "references": [], "event_ids": []},
        soul=load_seed_soul(),
    )


@pytest.fixture(autouse=True)
def _isolate_metrics(tmp_path, monkeypatch):
    monkeypatch.setenv("AMETRINE_AMY_METRICS_FILE", str(tmp_path / "metrics.jsonl"))
    monkeypatch.setattr("src.amy.service.activity.record_chat", lambda **kwargs: asyncio.sleep(0))


def test_metrics_record_whitelist_only_and_summarize(tmp_path, monkeypatch):
    path = tmp_path / "m.jsonl"
    monkeypatch.setenv("AMETRINE_AMY_METRICS_FILE", str(path))
    record_metric("turn", intent="answer", outcome="answered", latency_ms=12, message="SECRET BODY")
    record_metric("citation_open", index=1)
    raw = path.read_text(encoding="utf-8")
    assert "SECRET BODY" not in raw
    assert json.loads(raw.splitlines()[0])["intent"] == "answer"
    summary = summarize_metrics(path)
    assert summary["turns"] == 1 and summary["citation_opens"] == 1
    assert summary["by_intent"] == {"answer": 1}


def test_retrieval_failure_is_degraded_evidence_not_bare_409(monkeypatch):
    async def broken(**kwargs):
        raise HTTPException(status_code=409, detail="embedding 不一致")

    monkeypatch.setattr("src.amy.service._retrieve_kb", broken)
    events = _events(
        stream_amy_turn(
            _prepared(),
            history_service=_History(),
            llm_service=_LLM(),
            document_service=SimpleNamespace(),
        )
    )
    evidence = next(e for e in events if e["type"] == "evidence")
    assert evidence["status"] == "degraded"
    assert "embedding" in evidence["reason"]
    assert next(e for e in events if e["type"] == "done")["message_id"]


def test_stream_failure_persists_failed_message_and_emits_structured_error():
    events = _events(
        stream_amy_turn(
            _prepared(message="你好", scope={"mode": "off", "has_kb": False, "sources": [], "available": [], "excluded": [], "reason": "off"}),
            history_service=_History(),
            llm_service=_LLM(fail=True),
            document_service=SimpleNamespace(),
        )
    )
    error = next(e for e in events if e["type"] == "error")
    assert error["code"] == "stream_failed" and error["message"]
    done = next(e for e in events if e["type"] == "done")
    assert done["message_id"]


def test_link_task_to_amy_message_updates_only_owner_thread_message():
    conv_id, msg_id = uuid4(), uuid4()
    conv = SimpleNamespace(id=conv_id, user_id=1, mode="amy")
    msg = SimpleNamespace(id=msg_id, conversation_id=conv_id, meta={"turn": {"turn_id": "t1"}})

    class FakeDB:
        async def get(self, model, ident):
            if model is Conversation and ident == conv_id:
                return conv
            if model is Message and ident == msg_id:
                return msg
            return None

        async def commit(self):
            return None

    db = FakeDB()
    assert asyncio.run(
        link_task_to_amy_message(
            db,
            SimpleNamespace(id=1),
            {"thread_id": str(conv_id), "thread_message_id": str(msg_id)},
            "task-1",
        )
    )
    assert msg.meta["turn"]["task_id"] == "task-1"
    assert asyncio.run(
        link_task_to_amy_message(
            db,
            SimpleNamespace(id=2),
            {"thread_id": str(conv_id), "thread_message_id": str(msg_id)},
            "task-2",
        )
    ) is False
    assert msg.meta["turn"]["task_id"] == "task-1"
