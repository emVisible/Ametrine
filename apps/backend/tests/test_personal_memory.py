from __future__ import annotations

from datetime import date, datetime, timedelta

from src.personal.canonical import GMT8, ZERO, line_hash
from src.personal.memory import survey

TODAY = date(2026, 11, 22)


def row(seq: int, *, text: str, kind: str = "ask", actor: str = "哥哥",
        source: str = "live", days: int = 0, provenance: dict | None = None,
        prev: str = ZERO) -> dict:
    stamp = (datetime(2026, 11, 22, 12, tzinfo=GMT8)
             - timedelta(days=days)).isoformat(timespec="microseconds")
    body = {
        "v": 1, "seq": seq, "id": f"ev-{seq:06d}",
        "occurred_at": stamp, "recorded_at": stamp, "actor": actor,
        "source": source, "kind": kind, "text": text,
        "valid_from": stamp, "valid_until": None,
        "provenance": provenance or {}, "prev": prev,
    }
    body["hash"] = line_hash(body)
    return body


def test_survey_matches_the_three_memory_layers():
    rows = [
        row(1, text="我喜欢这个", days=20),
        row(2, text="[pref] ev-000001", kind="pref", actor="amy",
            provenance={"pref_of": "ev-000001"}),
        row(3, text="我们在做构建", source="house", days=0),
        row(4, text="晚安", source="house", days=0),
        row(5, text="很久以前", days=30),
    ]
    out = survey([*rows, {
        **row(6, text="[label] ev-000004 life", kind="label"),
        "provenance": {"label_of": "ev-000004", "sitting": "life"},
    }], today=TODAY)
    assert out["counts"]["labile"] == 1
    assert out["counts"]["stable"] == 1
    assert out["counts"]["barred"] == 2
    assert out["counts"]["dormant"] == 1
    assert out["meter"]["count"] == 1
    assert {item["event_id"] for item in out["items"]} == {"ev-000001", "ev-000004"}


def test_retract_and_expiry_are_not_memories():
    rows = [
        row(1, text="撤回这句", days=0),
        row(2, text="[retract] ev-000001", kind="retract", actor="amy",
            provenance={"retract_of": "ev-000001", "reason": "不再适用"}),
        row(3, text="失效这句", days=0),
        row(4, text="[expiry] ev-000003", kind="expiry", actor="amy",
            provenance={"expiry_of": "ev-000003", "reason": "已过期"}),
    ]
    out = survey(rows, today=TODAY)
    assert out["counts"]["barred"] == 3
    assert out["counts"]["retired"] == 1
    assert all(item["event_id"] != "ev-000001" for item in out["items"])
    closed = {item["event_id"]: item for item in out["closed"]}
    assert closed["ev-000001"]["status"] == "retracted"
    assert closed["ev-000001"]["reason"] == "不再适用"
    assert closed["ev-000001"]["closed_at"] == "2026-11-22"
    assert closed["ev-000003"]["status"] == "expired"
    assert closed["ev-000003"]["reason"] == "已过期"
    assert closed["ev-000003"]["closed_at"] == "2026-11-22"


def test_labels_are_metadata_not_events():
    rows = [row(1, text="普通一句")]
    rows.append({
        **row(2, text="[label] ev-000001 work", kind="label"),
        "provenance": {"label_of": "ev-000001", "sitting": "work"},
    })
    out = survey(rows, today=TODAY)
    assert out["counts"]["barred"] == 1
    assert out["counts"]["labile"] == 0


def test_confirmed_note_is_stable_and_plain_note_keeps_fading():
    confirmed = row(
        1, text="记住我喜欢 pytest", kind="note", actor="amy", source="amy",
        days=30, provenance={"amy_confirmed": True, "why": "user said keep"},
    )
    plain = row(2, text="普通笔记", kind="note", actor="amy", source="amy", days=0)
    out = survey([confirmed, plain], today=TODAY)
    by_id = {item["event_id"]: item for item in out["items"]}
    assert by_id["ev-000001"]["phase"] == "stable"
    assert "kept" in by_id["ev-000001"]["reasons"]
    assert by_id["ev-000002"]["phase"] == "labile"
    assert out["counts"]["stable"] == 1
    assert out["counts"]["labile"] == 1
    assert out["meter"]["count"] == 1

    retracted = row(
        3, text="[retract] ev-000001", kind="retract", actor="amy",
        provenance={"retract_of": "ev-000001", "reason": "不再适用"},
    )
    closed = survey([confirmed, plain, retracted], today=TODAY)
    assert "ev-000001" not in {item["event_id"] for item in closed["items"]}
    assert closed["closed"][0]["event_id"] == "ev-000001"


def test_empty_ledger_replay_is_empty_not_broken():
    from src.personal.replay import collect

    assert collect([])["verdict"] == "empty"
