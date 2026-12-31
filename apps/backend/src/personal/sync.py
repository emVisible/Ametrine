"""个人记忆增量同步：基于 append-only 账本游标返回变更快照与删除标记。

游标 `v1:<seq>:<hash16>` 绑定账本末尾行哈希。物理擦除会重算哈希链，
旧游标校验失败时返回 full + resync_required，让客户端安全全量重拉；
增量分页按账本 memory trace 游标推进，不复制第二份变更表。
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.models import PersonalLedger, PersonalMemoryItem

from .projection import item_to_dict

CURSOR_VERSION = "v1"
DEFAULT_SYNC_LIMIT = 200
MAX_SYNC_LIMIT = 500
FULL_MAX_ITEMS = 2000


def _now() -> datetime:
    return datetime.now(timezone.utc)


def encode_cursor(seq: int, hash_value: str | None) -> str:
    seq_int = max(0, int(seq or 0))
    if seq_int == 0:
        return f"{CURSOR_VERSION}:0:-"
    prefix = str(hash_value or "")[:16]
    return f"{CURSOR_VERSION}:{seq_int}:{prefix}" if prefix else f"{CURSOR_VERSION}:0:-"


def parse_cursor(raw: str | None) -> tuple[str, int, str]:
    """返回 (state, seq, hash_prefix)：empty / valid / invalid。"""
    text = str(raw or "").strip()
    if not text:
        return "empty", 0, ""
    parts = text.split(":")
    if len(parts) != 3 or parts[0] != CURSOR_VERSION:
        return "invalid", 0, ""
    try:
        seq = int(parts[1])
    except (TypeError, ValueError):
        return "invalid", 0, ""
    if seq < 0:
        return "invalid", 0, ""
    if seq == 0:
        return ("valid", 0, "") if parts[2] == "-" else ("invalid", 0, "")
    prefix = parts[2].strip()
    if len(prefix) != 16:
        return "invalid", 0, ""
    return "valid", seq, prefix


class MemorySyncService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def _head(self, tenant_id: int) -> PersonalLedger | None:
        return (
            await self.db.execute(
                select(PersonalLedger)
                .where(PersonalLedger.tenant_id == int(tenant_id))
                .order_by(PersonalLedger.seq.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

    async def _cursor_valid(
        self, tenant_id: int, seq: int, prefix: str
    ) -> bool:
        if seq == 0:
            return True
        row = (
            await self.db.execute(
                select(PersonalLedger).where(
                    PersonalLedger.tenant_id == int(tenant_id),
                    PersonalLedger.seq == int(seq),
                )
            )
        ).scalar_one_or_none()
        return row is not None and str(row.hash or "").startswith(prefix)

    def _item_dict(self, row: PersonalMemoryItem) -> dict[str, Any]:
        return item_to_dict(row, public_evidence=True)

    async def sync(
        self,
        tenant_id: int,
        *,
        cursor: Optional[str] = None,
        limit: int = DEFAULT_SYNC_LIMIT,
    ) -> dict[str, Any]:
        page_limit = max(1, min(int(limit), MAX_SYNC_LIMIT))
        head = await self._head(int(tenant_id))
        head_seq = int(head.seq) if head is not None else 0
        head_hash = str(head.hash) if head is not None else None
        state, since_seq, prefix = parse_cursor(cursor)
        valid = state == "valid" and await self._cursor_valid(
            int(tenant_id), since_seq, prefix
        )
        resync_required = state not in ("empty", "valid") or (
            state == "valid" and not valid
        )
        if state == "empty" or resync_required:
            rows = list(
                (
                    await self.db.execute(
                        select(PersonalMemoryItem)
                        .where(PersonalMemoryItem.tenant_id == int(tenant_id))
                        .order_by(
                            PersonalMemoryItem.updated_at.desc(),
                            PersonalMemoryItem.id.asc(),
                        )
                        .limit(FULL_MAX_ITEMS + 1)
                    )
                ).scalars().all()
            )
            truncated = len(rows) > FULL_MAX_ITEMS
            rows = rows[:FULL_MAX_ITEMS]
            return {
                "cursor": encode_cursor(head_seq, head_hash),
                "full": True,
                "resync_required": resync_required,
                "has_more": False,
                "truncated": truncated,
                "items": [self._item_dict(row) for row in rows],
                "deleted": [],
                "events": [],
                "head_seq": head_seq,
                "server_time": _now().isoformat(),
            }

        traces: list[PersonalLedger] = []
        if head_seq > since_seq:
            traces = list(
                (
                    await self.db.execute(
                        select(PersonalLedger)
                        .where(
                            PersonalLedger.tenant_id == int(tenant_id),
                            PersonalLedger.kind == "memory",
                            PersonalLedger.seq > since_seq,
                            PersonalLedger.seq <= head_seq,
                        )
                        .order_by(PersonalLedger.seq.asc())
                        .limit(page_limit + 1)
                    )
                ).scalars().all()
            )
        has_more = len(traces) > page_limit
        page = traces[:page_limit] if has_more else traces
        events: list[dict[str, Any]] = []
        changed_ids: list[str] = []
        for row in page:
            prov = row.provenance if isinstance(row.provenance, dict) else {}
            snapshot = prov.get("snapshot") if isinstance(prov.get("snapshot"), dict) else {}
            item_id = str(prov.get("memory_id") or snapshot.get("id") or "")
            op = str(prov.get("memory_op") or "")
            events.append(
                {"seq": int(row.seq), "op": op, "memory_id": item_id or None}
            )
            if item_id and item_id not in changed_ids:
                changed_ids.append(item_id)
        if has_more and page:
            tail = page[-1]
            next_cursor = encode_cursor(int(tail.seq), str(tail.hash or ""))
        else:
            next_cursor = encode_cursor(head_seq, head_hash)
        items: list[dict[str, Any]] = []
        deleted: list[str] = []
        if changed_ids:
            rows = (
                await self.db.execute(
                    select(PersonalMemoryItem).where(
                        PersonalMemoryItem.tenant_id == int(tenant_id),
                        PersonalMemoryItem.id.in_(changed_ids),
                    )
                )
            ).scalars().all()
            by_id = {row.id: row for row in rows}
            for item_id in changed_ids:
                row = by_id.get(item_id)
                if row is None:
                    deleted.append(item_id)
                else:
                    items.append(self._item_dict(row))
        return {
            "cursor": next_cursor,
            "full": False,
            "resync_required": False,
            "has_more": has_more,
            "truncated": False,
            "items": items,
            "deleted": deleted,
            "events": events,
            "head_seq": head_seq,
            "server_time": _now().isoformat(),
        }
