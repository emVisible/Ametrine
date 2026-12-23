"""Amy 自动范围解析：复用权限与 embedding 身份，不假定工作区↔知识库绑定。"""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.inference import bindings as inference_bindings
from src.models import Collection, Database, Document, User
from src.user.permissions.service import PermissionService, accessible_database_ids


def _public_pair(item: dict[str, Any]) -> dict[str, str]:
    return {
        "database_name": str(item["database_name"]),
        "collection_name": str(item["collection_name"]),
    }


def _public_excluded(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "database_name": str(item.get("database_name") or ""),
        "collection_name": str(item.get("collection_name") or ""),
        "reason": str(item.get("reason") or "embedding_mismatch"),
        "models": list(item.get("models") or []),
    }


def select_scope_sources(
    all_sources: list[dict[str, Any]],
    current_identity: str | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """按 embedding 身份给可读 KB 分组；同组全取，多组显式排除并说明原因。

    - 空集合（没有文档/无 embedding 记录）不构成冲突，跟随被选中的组；
    - 优先当前 embedding 身份所在组；否则选组内来源最多的一组（并列取字典序最小）；
    - 不静默混排不同向量空间。
    """
    if not all_sources:
        return [], []

    groups: dict[tuple[str, ...], list[dict[str, Any]]] = {}
    for source in all_sources:
        models = tuple(sorted({str(m) for m in (source.get("models") or []) if m}))
        groups.setdefault(models, []).append(source)

    non_empty_keys = [key for key in groups if key]
    empty_sources = groups.pop((), [])
    if not non_empty_keys:
        return list(all_sources), []

    if len(non_empty_keys) == 1:
        chosen_key = non_empty_keys[0]
        excluded: list[dict[str, Any]] = []
        chosen = list(groups[chosen_key])
    elif current_identity and any(current_identity in key for key in non_empty_keys):
        chosen_key = next(key for key in non_empty_keys if current_identity in key)
        chosen = list(groups[chosen_key])
        excluded = [
            {**source, "reason": "embedding_mismatch", "models": list(key)}
            for key in non_empty_keys
            if key != chosen_key
            for source in groups[key]
        ]
    else:
        chosen_key = sorted(
            non_empty_keys, key=lambda key: (-len(groups[key]), key)
        )[0]
        chosen = list(groups[chosen_key])
        excluded = [
            {**source, "reason": "embedding_mismatch", "models": list(key)}
            for key in non_empty_keys
            if key != chosen_key
            for source in groups[key]
        ]

    chosen.extend(empty_sources)
    chosen.sort(key=lambda s: (str(s["database_name"]), str(s["collection_name"])))
    return chosen, excluded


async def _accessible_sources(user: User, relation_db: AsyncSession) -> list[dict[str, Any]]:
    ids = await accessible_database_ids(relation_db, user.id)
    if ids is not None and not ids:
        return []
    visible_collections = await PermissionService(relation_db).accessible_collection_ids(user.id)
    if not visible_collections:
        return []
    query = (
        select(Database.name, Collection.name, Collection.id)
        .join(Collection, Collection.database_id == Database.id)
        .order_by(Database.name, Collection.name)
    )
    if ids is not None:
        query = query.where(Database.id.in_(ids))
    rows = (await relation_db.execute(query)).all()
    pairs = [
        (row[0], row[1])
        for row in rows
        if int(row[2]) in visible_collections
    ]
    if not pairs:
        return []

    model_query = (
        select(
            Database.name,
            Collection.name,
            Document.meta["embedding_model"].as_string(),
        )
        .join(Collection, Collection.database_id == Database.id)
        .join(Document, Document.collection_id == Collection.id)
    )
    if ids is not None:
        model_query = model_query.where(Database.id.in_(ids))
    models: dict[tuple[str, str], set[str]] = {}
    for db_name, collection_name, model in (await relation_db.execute(model_query)).all():
        if model:
            models.setdefault((str(db_name), str(collection_name)), set()).add(str(model))
    return [
        {
            "database_name": str(db_name),
            "collection_name": str(collection_name),
            "models": sorted(models.get((str(db_name), str(collection_name)), set())),
        }
        for db_name, collection_name in pairs
    ]


def _scope_payload(
    *,
    mode: str,
    all_sources: list[dict[str, Any]],
    chosen: list[dict[str, Any]],
    excluded: list[dict[str, Any]],
    reason: str | None = None,
) -> dict[str, Any]:
    return {
        "mode": mode,
        "has_kb": bool(chosen),
        "sources": [_public_pair(item) for item in chosen],
        "available": [_public_pair(item) for item in all_sources],
        "excluded": [_public_excluded(item) for item in excluded],
        "reason": reason,
    }


async def resolve_scope(
    user: User,
    relation_db: AsyncSession,
    permission_service: PermissionService,
    *,
    mode: str = "auto",
    requested_sources: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """解析本轮 KB 范围。显式请求先校验权限/存在性，再返回规范化来源。"""
    all_sources = await _accessible_sources(user, relation_db)
    available_by_pair = {
        (item["database_name"], item["collection_name"]): item for item in all_sources
    }

    if mode == "off":
        return _scope_payload(
            mode="off", all_sources=all_sources, chosen=[], excluded=[], reason="off"
        )

    if mode == "explicit":
        requested = list(requested_sources or [])
        if not requested:
            raise HTTPException(status_code=422, detail="显式范围至少需要选择一个知识库集合")
        chosen: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()
        for raw in requested:
            db_name = str(raw.get("database_name") or "").strip()
            col_name = str(raw.get("collection_name") or "").strip()
            if not db_name or not col_name:
                raise HTTPException(status_code=422, detail="范围来源需要 database_name 与 collection_name")
            key = (db_name, col_name)
            if key in seen:
                continue
            seen.add(key)
            await permission_service.require_read_collection(user.id, col_name)
            found = available_by_pair.get(key)
            if found is None:
                # 可能是越权来源（已在上面 403）或集合名不存在/属于其它库
                raise HTTPException(status_code=422, detail=f"知识库集合不存在：{db_name}/{col_name}")
            chosen.append(found)
        return _scope_payload(
            mode="explicit", all_sources=all_sources, chosen=chosen, excluded=[]
        )

    try:
        current_identity = inference_bindings.embedding_identity()
    except Exception:  # noqa: BLE001 远端 embedding 未绑定时，自动范围仍可返回可读来源；检索会走明确降级
        current_identity = None
    chosen, excluded = select_scope_sources(all_sources, current_identity)
    reason = "mixed_embeddings" if excluded else (None if chosen else "no_kb")
    return _scope_payload(
        mode="auto", all_sources=all_sources, chosen=chosen, excluded=excluded, reason=reason
    )
