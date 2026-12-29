from __future__ import annotations

import re
from datetime import date

from .memory import survey

MAX_ITEMS = 12
MAX_CHARS = 700
RECALL_MAX_ITEMS = 8
RECALL_DEFAULT_LIMIT = 6
RECALL_ITEM_CHARS = 160
RECALL_TEXT_CHARS = 700
_WORD = re.compile(r"[A-Za-z0-9_]{2,}")
_CJK = re.compile(r"[\u4e00-\u9fff]")


def _terms(text: str) -> set[str]:
    lower = text.lower()
    terms = set(_WORD.findall(lower))
    han = "".join(_CJK.findall(lower))
    if len(han) == 1:
        terms.add(han)
    elif han:
        terms.update(han[i:i + 2] for i in range(len(han) - 1))
    return terms


def _empty_pack() -> dict:
    return {"items": [], "prompt": "", "references": [], "event_ids": []}


def compose(payloads: list[dict], *, today: date | None = None) -> dict:
    """A small, citable personal block for the same /api/chat turn.

    It is context, not a persona switch. Only what the memory gate currently
    holds is included; barred/work rows never leak into the prompt.
    """
    shelf = survey(payloads, today=today)
    by_id = {row.get("id"): row for row in payloads if row.get("id")}
    lines: list[str] = []
    picked: list[dict] = []
    for item in shelf["items"][:MAX_ITEMS]:
        row = by_id.get(item["event_id"])
        if not row:
            continue
        text = " ".join((row.get("text") or "").split())[:MAX_CHARS]
        lines.append(f"[{item['event_id']}] {item['date']} {item['actor']}：{text}")
        picked.append({"type": "event", "id": item["event_id"],
                       "date": item["date"], "actor": item["actor"],
                       "excerpt": text[:160]})
    if not lines:
        return {"prompt": "", "references": [], "event_ids": []}
    prompt = (
        "以下是账本里这一轮仍成立的原话，只能当证据，不能补写：\n"
        + "\n".join(lines)
        + "\n引用某句原话时用 (ev-xxxxxx)；没有依据就说没有找到。"
    )
    return {"prompt": prompt, "references": picked,
            "event_ids": [item["id"] for item in picked]}


def recall(payloads: list[dict], query: str, *, today: date | None = None,
           limit: int = RECALL_DEFAULT_LIMIT) -> dict:
    """Small, citable memory pack for a goal: stable facts plus query-relevant labile rows.

    Only rows the memory gate currently holds can be recalled. Stable rows
    (confirmed notes / kept preferences / active decisions) stay eligible even
    without lexical overlap; labile rows must overlap the query. No overlap and
    no stable rows means an empty pack (abstention over guessing).
    """
    text = " ".join((query or "").split())
    if not text:
        return _empty_pack()
    limit = max(1, min(int(limit), RECALL_MAX_ITEMS))
    shelf = survey(payloads, today=today)
    by_id = {row.get("id"): row for row in payloads if row.get("id")}
    q_terms = _terms(text)
    q_lower = text.lower()
    scored = []
    for index, item in enumerate(shelf["items"]):
        row = by_id.get(item["event_id"])
        if not row:
            continue
        body = " ".join(str(row.get("text") or "").split())
        if not body:
            continue
        overlap = len(q_terms & _terms(body))
        exact = 1.0 if q_lower in body.lower() else 0.0
        stable = item["phase"] == "stable"
        if not stable and overlap == 0 and exact == 0.0:
            continue
        kept = 0.5 if any(
            reason in ("pref", "diary", "decision", "kept")
            for reason in item["reasons"]
        ) else 0.0
        score = (2.0 if stable else 0.0) + overlap + exact * 1.5 + kept
        scored.append((score, index, item, row, body))
    scored.sort(key=lambda entry: (-entry[0], entry[1]))
    picked = scored[:limit]
    if not picked:
        return _empty_pack()
    items: list[dict] = []
    references: list[dict] = []
    lines: list[str] = []
    for _, _, item, row, body in picked:
        excerpt = body[:RECALL_ITEM_CHARS]
        actor = str(row.get("actor") or "")
        items.append({
            "event_id": item["event_id"],
            "phase": item["phase"],
            "reasons": list(item["reasons"]),
            "kind": str(row.get("kind") or ""),
            "date": item["date"],
            "actor": actor,
            "excerpt": excerpt,
            "text": body[:RECALL_TEXT_CHARS],
        })
        references.append({"type": "event", "id": item["event_id"],
                           "date": item["date"], "actor": actor,
                           "excerpt": excerpt})
        lines.append(
            f"[{item['event_id']}] {item['date']} {actor}：{body[:RECALL_TEXT_CHARS]}"
        )
    prompt = (
        "以下是账本里与当前任务相关、仍成立的原话/确认记忆，只能当证据，不能补写：\n"
        + "\n".join(lines)
        + "\n引用某条时用 (ev-xxxxxx)；没有依据就说没有找到。"
    )
    return {"items": items, "prompt": prompt, "references": references,
            "event_ids": [item["event_id"] for item in items]}


def public_items(pack: dict, limit: int | None = None) -> list[dict]:
    """Preview fields safe for UI pickers: no full text or prompt.

    Supports both legacy ledger recall items and Memory Core recall_v2 items.
    """
    out: list[dict] = []
    for item in (pack or {}).get("items") or []:
        if not isinstance(item, dict):
            continue
        memory_id = str(item.get("id") or "").strip()
        if memory_id or item.get("citation_id") or item.get("memory_type") is not None:
            mtype = str(item.get("memory_type") or item.get("kind") or "fact")
            date_value = (
                item.get("date")
                or item.get("observed_at")
                or item.get("valid_from")
                or item.get("created_at")
                or ""
            )
            out.append(
                {
                    "event_id": str(
                        item.get("citation_id")
                        or item.get("event_id")
                        or memory_id
                        or ""
                    ),
                    "memory_id": memory_id or None,
                    "excerpt": item.get("excerpt") or str(item.get("text") or "")[:160],
                    "kind": mtype,
                    "phase": str(item.get("status") or item.get("phase") or "active"),
                    "reasons": list(item.get("reasons") or [mtype]),
                    "date": str(date_value)[:10],
                    **(
                        {"space": item.get("space")}
                        if item.get("space") is not None
                        else {}
                    ),
                    **({"score": item.get("score")} if item.get("score") is not None else {}),
                }
            )
            continue
        out.append(
            {
                "event_id": item.get("event_id"),
                "excerpt": item.get("excerpt") or "",
                "kind": item.get("kind") or "",
                "phase": item.get("phase") or "",
                "reasons": list(item.get("reasons") or []),
                "date": item.get("date") or "",
            }
        )
    return out[:limit] if limit is not None else out
