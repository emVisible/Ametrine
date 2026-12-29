"""M1：ContextAssembler section 顺序、包装、预算截断与 injection_trace 边界。"""

from __future__ import annotations

import asyncio
import json
import uuid
from types import SimpleNamespace

from src.agent import context as agent_context
from src.amy.service import PreparedAmyTurn, _build_messages
from src.amy.soul import load_seed_soul
from src.chat.dto import ChatRequest
from src.pa import project_context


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


def _prepared(*, user=None, personal=None, project_context_text="", project_meta=None):
    personal = personal or {
        "prompt": "以下是账本里这一轮仍成立的原话：\n[ev-1] 2026-12-10 用户：我住在上海",
        "references": [{"id": "ev-1", "excerpt": "我住在上海"}],
        "event_ids": ["ev-1"],
    }
    return PreparedAmyTurn(
        user=user or _user(),
        dto=ChatRequest(message="你好", surface="amy"),
        conversation=SimpleNamespace(id=uuid.uuid4(), mode="amy", updated_at=None),
        user_message=SimpleNamespace(id=uuid.uuid4(), content="你好", meta={}),
        history=[],
        intent="answer",
        intent_source="auto",
        turn_id=str(uuid.uuid4()),
        scope={
            "mode": "off",
            "has_kb": False,
            "sources": [],
            "available": [],
            "excluded": [],
            "reason": "off",
        },
        personal=personal,
        soul=load_seed_soul(),
        companion_profile="<companion>小助手</companion>",
        project_context=project_context_text,
        project_meta=project_meta or {},
    )


def test_amy_chat_bundle_order_wrappers_trace_and_legacy_compat():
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
        project_context_text="<project_state version=\"3\">项目资料</project_state>",
        project_meta={
            "projects": [
                {
                    "id": "ws-1",
                    "name": "Private Project Name",
                    "revision": 3,
                    "checkpoint_ids": [11, 12],
                    "session_ids": ["s-1"],
                }
            ],
            "untracked_private_blob": "不该进 trace 的原文",
        },
    )
    citations = [
        {"index": 1, "title": "资料一", "snippet": "片段", "source_type": "kb", "locator": {"document_id": "doc-1"}}
    ]
    messages, meta = _build_messages(prepared, citations, ["正文一"], "ok", None)
    system = messages[0]["content"]
    user_content = messages[-1]["content"]

    bundle = agent_context.build_amy_chat_bundle(prepared, citations, ["正文一"], "ok", None)
    assert [s.name for s in bundle.sections] == [
        "preferences",
        "companion_profile",
        "memory_preferences",
        "personal_memory",
        "project_state",
        "kb_references",
    ]
    assert bundle.blocks() == [s.text for s in bundle.sections]

    # 低权威内容不在 system；顺序与包装保持旧行为
    assert "<user_preferences>\n" not in system and "<memory_evidence>\n" not in system
    assert "<user_preferences>" in user_content
    assert "<memory_evidence>" in user_content
    assert "<companion>小助手</companion>" in user_content
    assert "<project_state" in user_content
    assert "<reference_material>" in user_content
    assert user_content.index("用户问题：你好") < user_content.index("<user_preferences>")
    assert user_content.index("<user_preferences>") < user_content.index("<companion>")
    assert user_content.index("<memory_evidence>") < user_content.index("<project_state")
    assert user_content.index("<project_state") < user_content.index("<reference_material>")

    # trace：只含来源 id/版本/长度/截断/哈希，不含个人正文、KB 正文或未声明元数据
    trace = meta["injection_trace"]
    assert trace == bundle.injection_trace
    assert [item["name"] for item in trace] == [s.name for s in bundle.sections]
    blob = json.dumps(trace, ensure_ascii=False)
    for forbidden in ("我住在上海", "正文一", "解释概念", "Private Project Name", "不该进 trace"):
        assert forbidden not in blob
    assert all(item["chars"] > 0 and len(item["sha256"]) == 16 for item in trace)
    assert meta["injection_truncated"] is False
    assert meta["soul_version"] == load_seed_soul().version
    assert meta["preference_source"] == "response"
    project_trace = next(item for item in trace if item["name"] == "project_state")
    assert project_trace["source"]["projects"][0] == {
        "id": "ws-1",
        "revision": 3,
        "checkpoint_ids": [11, 12],
        "session_ids": ["s-1"],
    }


def test_fit_sections_budget_truncates_deterministically_without_leaking_body():
    sections = [
        agent_context.ContextSection("a", "A" * 40, source={"type": "a"}),
        agent_context.ContextSection("b", "B" * 40, source={"type": "b"}),
        agent_context.ContextSection("c", "C" * 40, source={"type": "c"}),
    ]
    fitted = agent_context.fit_sections(sections, 50)
    joined = "\n\n".join(s.text for s in fitted if s.text)
    assert len(joined) <= 50
    assert fitted[0].truncated is False
    assert fitted[1].truncated is True
    assert fitted[1].text.endswith("…")
    assert fitted[2].text == "" and fitted[2].truncated is True
    # 再次执行结果一致
    assert [s.text for s in agent_context.fit_sections(sections, 50)] == [s.text for s in fitted]

    trace = [s.trace_entry() for s in fitted if s.text]
    assert trace[1]["truncated"] is True
    assert "B" not in json.dumps(trace, ensure_ascii=False)


def test_project_state_section_wraps_brief_and_truncated_flag(monkeypatch):
    async def fake_brief(db, workspace_id, *, workspace=None, max_chars=None):
        assert str(workspace_id) == "ws-1"
        assert max_chars == 500
        return {
            "text": '<project_state version="2">已确认内容</project_state>',
            "revision": 2,
            "sections": {"focus": ["项目焦点"]},
            "truncated": True,
        }

    monkeypatch.setattr(project_context, "build_project_brief", fake_brief)

    async def run():
        section = await agent_context.build_project_state_section(
            object(), "ws-1", max_chars=500
        )
        assert section is not None
        assert section.name == "project_state"
        assert section.truncated is True
        assert section.source == {
            "type": "project_state",
            "workspace_id": "ws-1",
            "revision": 2,
            "section_names": ["focus"],
        }
        assert "已确认内容" not in json.dumps(section.trace_entry(), ensure_ascii=False)

    asyncio.run(run())
