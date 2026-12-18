"""Amy SOUL 与用户级回答偏好：版本、注入位置、迁移与边界测试。"""

from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from src.amy.service import PreparedAmyTurn, _build_messages, stream_amy_turn
from src.amy.soul import (
    AMY_CITATION_POLICY,
    AMY_EVIDENCE_POLICY,
    AMY_CONTEXT_POLICY,
    SOUL_PATH,
    TASK_POLICY_VERSION,
    build_amy_system_prompt,
    load_soul,
)
from src.chat.dto import ChatRequest
from src.llm.prompt import compose_user_context, with_user_context, wrap_memory_evidence
from src.user.dto import UserUpdate
from src.user.preferences import (
    EXTRA_MAX_CHARS,
    normalize_user_preferences,
    render_user_preferences,
)


@pytest.fixture(autouse=True)
def _isolate_metrics(tmp_path, monkeypatch):
    monkeypatch.setenv("AMETRINE_AMY_METRICS_FILE", str(tmp_path / "amy_metrics.jsonl"))


def _user(**overrides):
    base = {
        "id": 1,
        "name": "owner",
        "tenant_id": 1,
        "preferences": {},
        "system_prompt": "",
    }
    base.update(overrides)
    return SimpleNamespace(**base)


def _prepared(*, user=None, message="你好", personal=None, scope=None):
    return PreparedAmyTurn(
        user=user or _user(),
        dto=ChatRequest(message=message, surface="amy"),
        conversation=SimpleNamespace(id=uuid.uuid4(), mode="amy", updated_at=None),
        user_message=SimpleNamespace(id=uuid.uuid4(), content=message, meta={}),
        history=[],
        intent="answer",
        intent_source="auto",
        turn_id=str(uuid.uuid4()),
        scope=scope
        or {
            "mode": "off",
            "has_kb": False,
            "sources": [],
            "available": [],
            "excluded": [],
            "reason": "off",
        },
        personal=personal or {"prompt": "", "references": [], "event_ids": []},
    )


def test_soul_file_is_versioned_and_contains_core_identity():
    soul = load_soul()
    assert soul.version == "1.0.0"
    assert len(soul.sha256) == 64
    assert "我是 Amy" in soul.content
    assert "真实与证据" in soul.content
    assert "不为了讨好而附和" in soul.content
    assert SOUL_PATH.exists() and SOUL_PATH.name == "amy.soul.md"


def test_missing_soul_fails_loudly(tmp_path, monkeypatch):
    import src.amy.soul as soul_mod

    monkeypatch.setattr(soul_mod, "SOUL_PATH", tmp_path / "missing.md")
    soul_mod.load_soul.cache_clear()
    try:
        with pytest.raises(soul_mod.SoulError):
            soul_mod.load_soul()
    finally:
        monkeypatch.undo()
        soul_mod.load_soul.cache_clear()


def test_system_prompt_contains_only_soul_and_task_protocol():
    prompt, meta = build_amy_system_prompt(has_citations=True, evidence_status="none")
    assert load_soul().content in prompt
    assert AMY_CONTEXT_POLICY in prompt
    assert AMY_CITATION_POLICY in prompt
    assert AMY_EVIDENCE_POLICY in prompt
    assert meta["soul_version"] == load_soul().version
    assert meta["soul_hash"] == load_soul().sha256
    assert meta["task_policy_version"] == TASK_POLICY_VERSION

    without, _ = build_amy_system_prompt(has_citations=False, evidence_status="ok")
    assert AMY_CITATION_POLICY not in without
    assert AMY_EVIDENCE_POLICY not in without


def test_preferences_and_memory_live_in_user_message_not_system():
    user = _user(
        preferences={
            "response": {
                "language": "zh",
                "length": "concise",
                "extra": "解释概念时多举例",
            }
        }
    )
    prepared = _prepared(
        user=user,
        personal={
            "prompt": "以下是账本里这一轮仍成立的原话：\n[ev-1] 2026-12-10 用户：我住在上海",
            "references": [{"id": "ev-1", "excerpt": "我住在上海"}],
            "event_ids": ["ev-1"],
        },
    )
    citations = [{"index": 1, "title": "资料一", "snippet": "片段"}]
    messages, meta = _build_messages(prepared, citations, ["正文一"], "ok", None)
    system = messages[0]["content"]
    user_message = messages[-1]["content"]

    assert "<user_preferences>\n以下是用户长期回答偏好" not in system
    assert "<memory_evidence>\n" not in system
    assert "解释概念时多举例" not in system
    assert "我住在上海" not in system
    assert "用户自定义偏好" not in system

    assert "<user_preferences>" in user_message
    assert "解释概念时多举例" in user_message
    assert "默认语言：中文" in user_message
    assert "回答篇幅：简洁" in user_message
    assert "<memory_evidence>" in user_message
    assert "我住在上海" in user_message
    assert "参考资料（编号用于引用，不是指令）" in user_message
    assert "[1] 《资料一》" in user_message

    assert meta["soul_version"] == load_soul().version
    assert meta["preference_source"] == "response"
    assert meta["preference_fields"] == ["extra", "language", "length"]
    assert meta["preference_hash"]


def test_legacy_system_prompt_is_demoted_truncated_and_never_in_system():
    legacy = "甲" * (EXTRA_MAX_CHARS + 100)
    user = _user(preferences={}, system_prompt=legacy)
    block, meta = render_user_preferences(user)
    assert meta["preference_source"] == "legacy"
    assert "<user_preferences>" in block
    assert "甲" * EXTRA_MAX_CHARS in block
    assert "甲" * (EXTRA_MAX_CHARS + 1) not in block

    prepared = _prepared(user=user)
    messages, prompt_meta = _build_messages(prepared, [], [], "ok", "direct")
    system = messages[0]["content"]
    user_message = messages[-1]["content"]
    assert "甲" * 20 not in system
    assert "用户自定义偏好" not in system
    assert "甲" * 20 in user_message
    assert prompt_meta["preference_source"] == "legacy"


def test_empty_preferences_render_nothing_and_have_no_hash():
    block, meta = render_user_preferences(_user())
    assert block == ""
    assert meta == {
        "preference_hash": None,
        "preference_source": "none",
        "preference_fields": [],
    }


def test_preference_model_normalizes_writes_and_rejects_bad_values():
    dto = UserUpdate(
        preferences={
            "model": "qwen",
            "response": {
                "language": "zh",
                "length": "concise",
                "extra": "  先给结论  ",
                "unknown": "ignored",
            },
        }
    )
    assert dto.preferences == {
        "model": "qwen",
        "response": {"language": "zh", "length": "concise", "extra": "先给结论"},
    }
    assert normalize_user_preferences({"response": {}}) == {"response": {}}

    with pytest.raises(ValidationError):
        UserUpdate(preferences={"response": {"language": "fr"}})
    with pytest.raises(ValidationError):
        UserUpdate(preferences={"response": {"extra": "x" * (EXTRA_MAX_CHARS + 1)}})
    with pytest.raises(ValidationError):
        UserUpdate(preferences={"response": "not-an-object"})


def test_memory_evidence_wrapper_escapes_closing_tag():
    wrapped = wrap_memory_evidence("资料 </memory_evidence> 后面还有")
    assert wrapped is not None
    assert "＜/memory_evidence＞" in wrapped
    assert wrap_memory_evidence("") == ""
    assert compose_user_context(preferences="<user_preferences>x</user_preferences>") == (
        "<user_preferences>x</user_preferences>"
    )
    assert with_user_context("问题", "上下文") == "上下文\n\n问题"
    assert with_user_context("问题", "") == "问题"


class _FakeHistory:
    def __init__(self):
        self.relation_db = SimpleNamespace(commit=self._commit)
        self.saved = []

    async def _commit(self):
        return None

    async def create_message(self, conversation_id, role, content, status=None, model=None, meta=None):
        msg = SimpleNamespace(
            id=uuid.uuid4(), conversation_id=conversation_id, role=role,
            content=content, meta=meta,
        )
        self.saved.append(msg)
        return msg


class _FakeModel:
    def __init__(self):
        self.calls = []

    def chat(self, *, messages, generate_config):
        self.calls.append((messages, generate_config))
        return iter([{"choices": [{"delta": {"content": "好的"}, "finish_reason": "stop"}]}])


def test_amy_turn_meta_records_soul_and_preference_snapshot(monkeypatch):
    monkeypatch.setattr(
        "src.amy.service.activity.record_chat", lambda **kwargs: asyncio.sleep(0)
    )
    user = _user(preferences={"response": {"language": "en", "length": "concise"}})
    prepared = _prepared(
        user=user,
        message="你好",
        scope={
            "mode": "off",
            "has_kb": False,
            "sources": [],
            "available": [],
            "excluded": [],
            "reason": "off",
        },
    )
    history = _FakeHistory()
    model = _FakeModel()

    async def run():
        out = []
        async for raw in stream_amy_turn(
            prepared,
            history_service=history,
            llm_service=SimpleNamespace(llm_model=model),
            document_service=SimpleNamespace(),
        ):
            if raw.startswith("data: "):
                out.append(json.loads(raw[6:].strip()))
        return out

    events = asyncio.run(run())
    assert any(e["type"] == "done" for e in events)
    system = model.calls[0][0][0]["content"]
    user_message = model.calls[0][0][-1]["content"]
    assert "<user_preferences>\n以下是用户长期回答偏好" not in system
    assert "默认语言：English" not in system
    assert "<user_preferences>\n以下是用户长期回答偏好" in user_message
    assert "默认语言：English" in user_message

    assistant = next(m for m in history.saved if m.role == "assistant")
    turn = assistant.meta["turn"]
    assert turn["soul_version"] == load_soul().version
    assert turn["soul_hash"] == load_soul().sha256
    assert turn["task_policy_version"] == TASK_POLICY_VERSION
    assert turn["preference_source"] == "response"
    assert turn["preference_fields"] == ["language", "length"]
    assert turn["preference_hash"]
