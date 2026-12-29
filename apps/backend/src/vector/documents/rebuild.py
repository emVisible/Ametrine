"""把知识库集合重建为带文档治理标量字段的 Milvus schema v2（从 PG 分块重嵌入）。

破坏性操作：需要 confirm=True 才执行；先重建向量集合，PG 原文/分块不动。
"""

from __future__ import annotations

from typing import Any

import anyio
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.inference import bindings as inference_bindings
from src.models import Collection, Database, Document, DocumentChunk
from src.vector.collections.service import CollectionService
from src.vector.documents.metadata import (
    VECTOR_METADATA_FIELDS,
    apply_document_vector_fields,
)


async def rebuild_collection(
    db: AsyncSession,
    *,
    database_name: str,
    collection_name: str,
    milvus,
    embedding_model,
    confirm: bool = False,
) -> dict[str, Any]:
    if confirm is not True:
        raise HTTPException(status_code=422, detail="重建集合需要 confirm=true")
    row = (
        await db.execute(
            select(Collection, Database)
            .join(Database, Database.id == Collection.database_id)
            .where(Collection.name == collection_name, Database.name == database_name)
        )
    ).first()
    if row is None:
        raise HTTPException(status_code=404, detail="集合不存在或不属于该知识库")
    collection, _database = row
    pairs = (
        await db.execute(
            select(DocumentChunk, Document)
            .join(Document, Document.id == DocumentChunk.doc_id)
            .where(Document.collection_id == collection.id)
            .order_by(Document.created_at.asc(), DocumentChunk.id.asc())
        )
    ).all()
    documents = {
        doc.id: doc
        for doc, in (await db.execute(select(Document).where(Document.collection_id == collection.id))).all()
    }

    milvus.use_database(database_name)
    try:
        if milvus.has_collection(collection_name=collection_name):
            milvus.drop_collection(collection_name=collection_name)
    except Exception:
        # Fake/部分客户端 drop_collection 参数不同；重抛以免掩盖真实失败。
        raise
    await CollectionService(milvus).collection_create_service(
        collection_name=collection_name,
        database_name=database_name,
        description=f"rebuild {collection_name}",
    )

    inserted = 0
    batch: list[dict[str, Any]] = []
    available = set(VECTOR_METADATA_FIELDS) | {
        "source_type",
        "embedding_model",
        "created_at",
    }
    for chunk, doc in pairs:
        if not chunk.content.strip():
            continue
        embeddings = await anyio.to_thread.run_sync(
            embedding_model.embed_documents, [chunk.content]
        )
        if not embeddings:
            continue
        item = {
            "embedding": [float(x) for x in embeddings[0]],
            "doc_id": str(chunk.doc_id),
            "chunk_id": int(chunk.id),
            "source_type": "document",
            "embedding_model": inference_bindings.embedding_identity(),
            "created_at": int(chunk.id),
        }
        document = documents.get(doc.id) or doc
        apply_document_vector_fields(item, document, available)
        batch.append(item)
        if len(batch) >= 50:
            milvus.insert(collection_name=collection_name, data=batch)
            inserted += len(batch)
            batch = []
    if batch:
        milvus.insert(collection_name=collection_name, data=batch)
        inserted += len(batch)
    if inserted:
        milvus.flush(collection_name=collection_name)
    return {
        "database_name": database_name,
        "collection_name": collection_name,
        "documents": len(documents),
        "chunks": inserted,
        "schema": "v2",
    }
