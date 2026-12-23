"""分块级 ACL 在重分块时的迁移决策（纯函数，便于测试）。

规则：
- 普通继承分块：重分块后仍继承文档，无需迁移；
- 带例外 ACL（inherit_acl=False 或有 chunk relation）的旧分块：按内容哈希匹配新分块；
  匹配上的复制 inherit_acl 与 relation 授权；匹配不上的新分块默认 fail-closed
  （inherit_acl=False，标记 pending_review），交管理员复核，绝不自动放宽为继承。
"""

from __future__ import annotations

import hashlib
from typing import Any


def content_hash(text: str) -> str:
    normalized = " ".join((text or "").split())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def content_anchor(text: str) -> dict[str, Any]:
    return {"text_sha256": content_hash(text)}


def plan_rechunk_acl(
    old_chunks: list[dict[str, Any]],
    new_chunks: list[dict[str, Any]],
    relations_by_old_chunk_id: dict[int, list[Any]],
) -> dict[str, Any]:
    """返回新分块的 ACL 计划。

    old_chunks: [{"id", "content", "inherit_acl"}]
    new_chunks: [{"index", "content"}]
    relations_by_old_chunk_id: {old_id: [relation-like]}
    """
    restricted_old: list[dict[str, Any]] = []
    for chunk in old_chunks:
        cid = int(chunk["id"])
        relations = relations_by_old_chunk_id.get(cid) or []
        if not bool(chunk.get("inherit_acl", True)) or relations:
            restricted_old.append({**chunk, "relations": list(relations)})

    if not restricted_old:
        return {
            "plans": [
                {"index": int(new["index"]), "inherit_acl": True, "anchor": {},
                 "relations": [], "pending_review": False}
                for new in new_chunks
            ],
            "migrated_old_ids": [],
            "unmapped_old_ids": [],
            "pending_new_indexes": [],
        }

    by_hash: dict[str, list[dict[str, Any]]] = {}
    for chunk in restricted_old:
        by_hash.setdefault(content_hash(str(chunk.get("content") or "")), []).append(chunk)
    restricted_ids = {int(c["id"]) for c in restricted_old}
    unrestricted_hashes = {
        content_hash(str(chunk.get("content") or ""))
        for chunk in old_chunks
        if int(chunk["id"]) not in restricted_ids
    }

    plans: list[dict[str, Any]] = []
    matched_old_ids: set[int] = set()
    pending_indexes: list[int] = []
    for new in new_chunks:
        idx = int(new["index"])
        digest = content_hash(str(new.get("content") or ""))
        matches = by_hash.get(digest) or []
        if not matches and digest in unrestricted_hashes:
            # 命中未受限旧分块的内容：沿用默认继承，不因同文档有其它受限分块而误伤。
            plans.append(
                {"index": idx, "inherit_acl": True, "anchor": {},
                 "relations": [], "pending_review": False}
            )
            continue
        if not matches:
            pending_indexes.append(idx)
            plans.append(
                {
                    "index": idx,
                    "inherit_acl": False,
                    "anchor": {
                        "text_sha256": digest,
                        "pending_review": True,
                        "reason": "rechunk_acl_unmapped",
                    },
                    "relations": [],
                    "pending_review": True,
                }
            )
            continue
        inherit_acl = all(bool(m.get("inherit_acl", True)) for m in matches)
        relations: list[Any] = []
        for match in matches:
            matched_old_ids.add(int(match["id"]))
            relations.extend(match["relations"])
        plans.append(
            {
                "index": idx,
                "inherit_acl": inherit_acl,
                "anchor": {"text_sha256": digest},
                "relations": relations,
                "pending_review": False,
            }
        )
    unmapped_old = [int(c["id"]) for c in restricted_old if int(c["id"]) not in matched_old_ids]
    return {
        "plans": plans,
        "migrated_old_ids": sorted(matched_old_ids),
        "unmapped_old_ids": unmapped_old,
        "pending_new_indexes": pending_indexes,
    }
