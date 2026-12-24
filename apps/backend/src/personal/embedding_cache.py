"""Optional derived vector cache for memory recall (Postgres JSON embeddings).

Never exports/backs up vectors; cache rows are disposable and fail-open to lexical.
"""

from __future__ import annotations

import math
from typing import Any

import anyio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.inference import bindings as inference_bindings
from src.models import PersonalMemoryEmbedding, User
from src.user.preferences import user_memory_preferences

from .typed import content_hash

VECTOR_BACKFILL_LIMIT = 32
VECTOR_MAX_TEXT_CHARS = 1200


def embedding_status() -> dict[str, Any]:
    try:
        mode = inference_bindings.current_mode()
        identity = inference_bindings.embedding_identity()
        return {
            "available": True,
            "identity": str(identity),
            "remote": mode == "remote",
        }
    except Exception:  # noqa: BLE001 unavailable/unbound embedding is a normal fallback path
        try:
            remote = inference_bindings.current_mode() == "remote"
        except Exception:  # noqa: BLE001
            remote = False
        return {"available": False, "identity": None, "remote": remote}


def _memory_text(item: dict[str, Any]) -> str:
    body = " ".join(
        str(item.get(key) or "") for key in ("text", "title", "summary")
    ).strip()
    return body[:VECTOR_MAX_TEXT_CHARS]


def _item_hash(item: dict[str, Any]) -> str:
    return str(
        item.get("content_hash")
        or content_hash(
            text=str(item.get("text") or ""),
            memory_type=str(item.get("memory_type") or "fact"),
            space=str(item.get("space") or "user_core"),
            entity_key=item.get("entity_key"),
        )
    )


def _cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na <= 0 or nb <= 0:
        return 0.0
    return max(0.0, min(1.0, dot / (na * nb)))


def _embed_query(text: str) -> list[float]:
    from src.client import get_embedding_model  # noqa: PLC0415

    return list(get_embedding_model().embed_query(text))


def _embed_documents(texts: list[str]) -> list[list[float]]:
    from src.client import get_embedding_model  # noqa: PLC0415

    return [list(vec) for vec in get_embedding_model().embed_documents(texts)]


async def vector_scores(
    db: AsyncSession,
    *,
    tenant_id: int,
    user: User | None,
    query: str,
    items: list[dict[str, Any]],
) -> tuple[dict[str, float], dict[str, Any]]:
    if user is None:
        return {}, {"name": "vector", "status": "disabled", "reason": "no_user"}
    prefs = user_memory_preferences(user)
    if not bool(prefs.get("semantic_recall", False)):
        return {}, {"name": "vector", "status": "disabled", "reason": "preference"}
    status = embedding_status()
    if not status["available"]:
        return {}, {"name": "vector", "status": "unavailable", "reason": "no_embedding_binding"}
    if status["remote"] and not bool(prefs.get("remote_embedding_allowed", False)):
        return {}, {"name": "vector", "status": "disabled", "reason": "remote_consent"}
    if not items:
        return {}, {"name": "vector", "status": "ok", "candidates": 0, "embedded": 0}

    identity = str(status["identity"])
    item_by_id = {str(item["id"]): item for item in items}
    cached: dict[str, list[float]] = {}
    embedded = 0
    try:
        async with AsyncSession(bind=db.bind, expire_on_commit=False) as cache_db:
            rows = list(
                (
                    await cache_db.execute(
                        select(PersonalMemoryEmbedding).where(
                            PersonalMemoryEmbedding.tenant_id == int(tenant_id),
                            PersonalMemoryEmbedding.identity == identity,
                            PersonalMemoryEmbedding.item_id.in_(list(item_by_id)),
                        )
                    )
                ).scalars().all()
            )
            by_id = {row.item_id: row for row in rows}
            stale_ids: list[str] = []
            for item_id, item in item_by_id.items():
                row = by_id.get(item_id)
                if row is not None and row.content_hash == _item_hash(item):
                    vec = list(row.vector or [])
                    if vec:
                        cached[item_id] = [float(x) for x in vec]
                else:
                    stale_ids.append(item_id)
            to_embed = stale_ids[:VECTOR_BACKFILL_LIMIT]
            if to_embed:
                texts = [_memory_text(item_by_id[item_id]) for item_id in to_embed]
                vectors = await anyio.to_thread.run_sync(_embed_documents, texts)
                if len(vectors) != len(texts):
                    raise ValueError("embedding batch size mismatch")
                for item_id, vector in zip(to_embed, vectors):
                    vec = [float(x) for x in vector]
                    if not vec:
                        continue
                    cached[item_id] = vec
                    row = by_id.get(item_id)
                    digest = _item_hash(item_by_id[item_id])
                    if row is None:
                        cache_db.add(
                            PersonalMemoryEmbedding(
                                tenant_id=int(tenant_id),
                                item_id=item_id,
                                identity=identity,
                                content_hash=digest,
                                dim=len(vec),
                                vector=vec,
                            )
                        )
                    else:
                        row.content_hash = digest
                        row.dim = len(vec)
                        row.vector = vec
                    embedded += 1
                if embedded:
                    await cache_db.commit()
    except Exception:  # noqa: BLE001 embedding/cache failures fall back to lexical/graph
        return {}, {"name": "vector", "status": "unavailable", "reason": "embedding_failed"}

    if not cached:
        return {}, {
            "name": "vector", "status": "ok", "candidates": 0, "embedded": 0,
            "identity": identity,
        }
    try:
        query_vec = await anyio.to_thread.run_sync(
            _embed_query, " ".join(query.split())[:VECTOR_MAX_TEXT_CHARS]
        )
        query_vec = [float(x) for x in query_vec]
    except Exception:  # noqa: BLE001
        return {}, {"name": "vector", "status": "unavailable", "reason": "embedding_failed"}
    scores: dict[str, float] = {}
    for item_id, vec in cached.items():
        cosine = _cosine(query_vec, vec)
        if cosine > 0:
            scores[item_id] = cosine
    return scores, {
        "name": "vector",
        "status": "ok",
        "candidates": len(scores),
        "embedded": embedded,
        "identity": identity,
    }
