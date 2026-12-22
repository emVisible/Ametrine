from __future__ import annotations

from datetime import date

from src.personal.context import compose, public_items, recall
from tests.test_personal_memory import TODAY, row


def test_context_contains_only_held_rows_and_keeps_ids():
    rows = [
        row(1, text="今天很好", days=0),
        row(2, text="我喜欢这个", days=20),
        row(3, text="[pref] ev-000002", kind="pref", actor="amy",
            provenance={"pref_of": "ev-000002"}),
        row(4, text="构建谈话", source="house", days=0),
    ]
    out = compose(rows, today=TODAY)
    assert "ev-000001" in out["prompt"]
    assert "ev-000002" in out["prompt"]
    assert "ev-000004" not in out["prompt"]
    assert {item["id"] for item in out["references"]} == {"ev-000001", "ev-000002"}
    assert out["event_ids"] == ["ev-000002", "ev-000001"]


def test_empty_memory_composes_nothing():
    out = compose([row(1, text="很久以前", days=30)], today=TODAY)
    assert out == {"prompt": "", "references": [], "event_ids": []}


def test_context_excludes_retracted_and_expired_rows():
    rows = [
        row(1, text="撤回这句", days=0),
        row(2, text="[retract] ev-000001", kind="retract", actor="amy",
            provenance={"retract_of": "ev-000001"}),
        row(3, text="失效这句", days=0),
        row(4, text="[expiry] ev-000003", kind="expiry", actor="amy",
            provenance={"expiry_of": "ev-000003"}),
    ]
    assert compose(rows, today=TODAY) == {
        "prompt": "", "references": [], "event_ids": []
    }


def test_confirmed_note_enters_context_but_plain_note_does_not():
    rows = [
        row(1, text="记住我喜欢 pytest", kind="note", actor="amy",
            source="amy", days=20,
            provenance={"amy_confirmed": True, "why": "user said keep"}),
        row(2, text="普通笔记", kind="note", actor="amy", source="amy", days=10),
    ]
    out = compose(rows, today=TODAY)
    assert out["event_ids"] == ["ev-000001"]
    assert "记住我喜欢 pytest" in out["prompt"]
    assert "ev-000002" not in out["prompt"]


def test_recall_keeps_stable_and_only_relevant_labile():
    rows = [
        row(1, text="记住以后回答先给结论", kind="note", actor="amy",
            source="amy", days=20,
            provenance={"amy_confirmed": True, "why": "user said keep"}),
        row(2, text="今天调试了登录接口", days=0),
        row(3, text="周五要发版", days=0),
        row(4, text="很久以前的登录记录", days=20),
        row(5, text="构建时用 pnpm 不要用 npm", source="house", days=0),
    ]
    pack = recall(rows, "帮我修复登录问题", today=TODAY, limit=4)
    ids = [item["event_id"] for item in pack["items"]]
    assert "ev-000001" in ids  # stable confirmed note, no lexical overlap needed
    assert "ev-000002" in ids  # labile row overlapping the goal
    assert "ev-000003" not in ids  # unrelated labile row
    assert "ev-000004" not in ids  # dormant row
    assert "ev-000005" not in ids  # house/work row stays barred
    assert pack["event_ids"] == ids
    assert all(f"[{event_id}]" in pack["prompt"] for event_id in ids)
    preview = public_items(pack)
    assert preview and "text" not in preview[0]
    assert preview[0]["event_id"] == ids[0]


def test_recall_abstains_without_stable_or_overlapping_memory():
    rows = [
        row(1, text="今天天气不错", days=0),
        row(2, text="很久以前的事情", days=30),
    ]
    assert recall(rows, "帮我修复登录问题", today=TODAY)["items"] == []
    assert recall(rows, "   ", today=TODAY)["items"] == []


def test_recall_excludes_retracted_and_expired_rows():
    rows = [
        row(1, text="记住登录用 OAuth", kind="note", actor="amy", source="amy",
            days=20, provenance={"amy_confirmed": True}),
        row(2, text="[retract] ev-000001", kind="retract", actor="amy",
            provenance={"retract_of": "ev-000001", "reason": "已改为密码登录"}),
        row(3, text="登录超时五分钟", days=0),
        row(4, text="[expiry] ev-000003", kind="expiry", actor="amy",
            provenance={"expiry_of": "ev-000003", "reason": "已过期"}),
    ]
    assert recall(rows, "修复登录问题", today=TODAY)["items"] == []
