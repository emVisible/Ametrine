"""共享文档入库核心：解析 → 去重 → 向量化 → PG/Milvus 写入 → 失败清理。

同步上传与异步入库 worker 走同一份实现，避免两条路径的去重/清理语义漂移。
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from time import time
from uuid import UUID, uuid4

import anyio
from fastapi import HTTPException
from sqlalchemy import delete, select

from src.inference import bindings as inference_bindings
from src.middleware.logger import config_logger
from src.models import Document, DocumentChunk, PluginAudit
from src.vector.documents.loader import ParserUnavailable, process_documents
from src.vector.documents.metadata import apply_document_vector_fields, document_vector_fields
from .dedupe import (
    dedupe_chunks,
    detect_near_duplicates,
    document_duplicate_info,
    existing_chunk_hashes,
    record_review_candidates,
)
from .versioning import normalize_status, normalized_text_hash


def collection_fields(milvus, collection_name: str) -> set[str]:
    collection = milvus.describe_collection(collection_name=collection_name)
    return {field["name"] for field in collection.get("fields", [])}


def _parse_chunks(file_path: str):
    return process_documents(is_multiple=False, file_path=file_path)


async def parse_unique_chunks(
    stored_path: Path,
    embedding_model,
    *,
    db,
    collection_id: int,
    exclude_group: str | None = None,
    exclude_document_id=None,
):
    """解析并做分块级去重/向量化；返回 (唯一分块, 向量, 哈希, 跳过块数与原文哈希)。"""
    raw_chunks = await anyio.to_thread.run_sync(_parse_chunks, str(stored_path))
    existing = await existing_chunk_hashes(
        db,
        collection_id,
        exclude_group=exclude_group,
        exclude_document_id=exclude_document_id,
    )
    unique, hashes, skipped = dedupe_chunks(raw_chunks, existing)
    if raw_chunks and not unique:
        raise HTTPException(
            status_code=409,
            detail="文档分块与集合内已有内容完全重复，未重复写入索引",
        )
    embeddings = await anyio.to_thread.run_sync(
        embedding_model.embed_documents, [c.page_content for c in unique]
    )
    if len(unique) != len(embeddings):
        raise RuntimeError("分块数量与向量数量不一致")
    normalized = normalized_text_hash("\n".join(c.page_content for c in raw_chunks))
    return unique, embeddings, hashes, skipped, normalized, raw_chunks


async def _safe_delete_vectors(milvus, collection_name: str, document_id) -> None:
    try:
        try:
            milvus.load_collection(collection_name=collection_name)
        except Exception:  # noqa: BLE001 新集合可能还没被加载；delete 失败由外层兜住
            pass
        milvus.delete(
            collection_name=collection_name,
            filter='doc_id == "%s"' % str(document_id),
        )
        milvus.flush(collection_name=collection_name)
    except Exception as exc:  # noqa: BLE001 清理尽力而为
        config_logger.warning(
            "kb ingest vector cleanup failed for %s: %s", document_id, type(exc).__name__
        )


async def ingest_document_file(
    *,
    db,
    pg_service,
    milvus,
    embedding_model,
    collection_id: int,
    collection_name: str,
    database_name: str,
    user_id: int | None,
    user_name: str,
    tenant_id: int | None,
    stored_path: Path,
    relative_path: str,
    title: str,
    digest: str,
    size_bytes: int,
    doc_group_id: str | None = None,
    version_label: str | None = None,
    status: str = "active",
    valid_from=None,
    valid_to=None,
    source_url: str | None = None,
    language: str | None = None,
    domain: str | None = None,
    tags: list[str] | None = None,
    meta_extra: dict | None = None,
    supersedes_id: str | None = None,
    document_id: UUID | None = None,
    unlink_file_on_error: bool = True,
) -> dict:
    """落一份原文到 PG + Milvus。失败时清理新建记录、向量与（可选）原文文件。"""
    document_id = document_id or uuid4()
    group_key = str(doc_group_id).strip() if doc_group_id and str(doc_group_id).strip() else str(document_id)
    created_doc = False

    async def cleanup():
        nonlocal created_doc
        await _safe_delete_vectors(milvus, collection_name, document_id)
        try:
            await db.rollback()
        except Exception:  # noqa: BLE001
            pass
        if created_doc:
            try:
                await db.execute(
                    delete(DocumentChunk).where(DocumentChunk.doc_id == document_id)
                )
                await db.execute(delete(Document).where(Document.id == document_id))
                await db.commit()
                created_doc = False
            except Exception as exc:  # noqa: BLE001
                await db.rollback()
                config_logger.error(
                    "kb ingest PG cleanup failed for %s: %s", document_id, exc
                )
        if unlink_file_on_error:
            try:
                stored_path.unlink(missing_ok=True)
            except OSError:
                pass

    try:
        # 1) 解析（在写任何 PG 之前）与重复预检
        raw_chunks = await anyio.to_thread.run_sync(_parse_chunks, str(stored_path))
        normalized_hash = normalized_text_hash("\n".join(c.page_content for c in raw_chunks))
        dup = await document_duplicate_info(
            db,
            collection_id,
            sha256=digest,
            normalized_hash=normalized_hash,
            exclude_document_id=document_id,
        )
        same = dup.get("same_collection_exact") or dup.get("same_collection_normalized")
        allow_new_version = False
        siblings = list(
            (
                await db.execute(
                    select(Document).where(
                        Document.collection_id == collection_id,
                        Document.doc_group_id == group_key,
                        Document.id != document_id,
                        Document.status == "active",
                    )
                )
            ).scalars().all()
        )
        if siblings:
            clean_label = (str(version_label).strip() if version_label else "")
            if clean_label and any((item.version_label or "") == clean_label for item in siblings):
                raise HTTPException(
                    status_code=409,
                    detail=f"同版本组已存在生效的版本 {clean_label}，请更换 version_label 或走版本审阅",
                )
            if normalize_status(status) == "active" and clean_label:
                allow_new_version = True
                if not supersedes_id:
                    supersedes_id = str(siblings[0].id)
            elif normalize_status(status) == "active" and not clean_label:
                raise HTTPException(
                    status_code=409,
                    detail="同版本组已有生效版本；新增生效版本必须指定新的 version_label",
                )
        if same is not None:
            same_group = same.doc_group_id or str(same.id)
            same_version = same.version_label
            allow_new_version = bool(
                doc_group_id
                and str(doc_group_id).strip() == same_group
                and version_label
                and str(version_label).strip() != (same_version or "")
            )
            if not allow_new_version:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"该内容已存在于集合 {collection_name}（{same.title}，{same.id}）。"
                        "如需作为新版本入库，请指定相同的 doc_group_id 与新的 version_label。"
                    ),
                )
            if not supersedes_id:
                supersedes_id = str(same.id)

        existing = await existing_chunk_hashes(
            db,
            collection_id,
            exclude_group=group_key if allow_new_version else None,
            exclude_document_id=document_id,
        )
        unique_chunks, hashes, skipped = dedupe_chunks(raw_chunks, existing)
        if raw_chunks and not unique_chunks:
            raise HTTPException(
                status_code=409,
                detail="文档分块与集合内已有内容完全重复，未重复写入索引",
            )
        embeddings = await anyio.to_thread.run_sync(
            embedding_model.embed_documents,
            [c.page_content for c in unique_chunks],
        )
        if len(unique_chunks) != len(embeddings):
            raise RuntimeError("分块数量与向量数量不一致")

        cross_hint = [
            {
                "document_id": str(item.id),
                "title": item.title,
                "collection_id": item.collection_id,
            }
            for item in dup.get("cross_collection") or []
        ]
        # 2) 近似重复/版本冲突候选（只记录，不删改）
        near = await detect_near_duplicates(
            db,
            collection_id,
            raw_chunks,
            exclude_document_id=document_id,
            exclude_group=group_key,
            threshold=0.82,
        )

        # 3) PG 文档
        meta = {
            "source": str((raw_chunks[0].metadata or {}).get("source", "")) if raw_chunks else "",
            "stored_path": relative_path,
            "sha256": digest,
            "size_bytes": size_bytes,
            "index_status": "pending",
            "embedding_model": inference_bindings.embedding_identity(),
            "dedupe": {
                "chunks_total": len(raw_chunks),
                "chunks_indexed": len(unique_chunks),
                "chunks_skipped_duplicate": skipped,
                "cross_collection_matches": cross_hint,
            },
            **(meta_extra or {}),
        }
        requested_status = normalize_status(status)
        create_status = "draft" if (allow_new_version and requested_status == "active") else requested_status
        try:
            document_row = await pg_service.document_create_service(
                id=document_id,
                title=title,
                uploader=user_name,
                collection_id=collection_id,
                meta=meta,
                doc_group_id=group_key,
                version_label=version_label,
                status=create_status,
                valid_from=valid_from,
                valid_to=valid_to,
                source_url=source_url,
                language=language,
                domain=domain,
                tags=tags or [],
                normalized_hash=normalized_hash,
                supersedes_id=supersedes_id,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        created_doc = True

        # 4) PG 分块 + Milvus 插入
        created_at = int(time())
        data = []
        for index, (chunk, embedding, content_hash) in enumerate(
            zip(unique_chunks, embeddings, hashes)
        ):
            chunk_meta = chunk.metadata or {}
            row = await pg_service.chunk_create_service(
                doc_id=document_id,
                content=chunk.page_content,
                section_path=chunk_meta.get("section_path"),
                ordinal=int(chunk_meta.get("ordinal", index)),
                page=chunk_meta.get("page"),
                content_hash=content_hash,
            )
            data.append(
                {
                    "embedding": [float(x) for x in embedding],
                    "doc_id": str(document_id),
                    "chunk_id": row.id,
                }
            )
        vector_exists = False
        milvus.use_database(db_name=database_name)
        try:
            vector_exists = bool(milvus.has_collection(collection_name=collection_name))
        except Exception:  # noqa: BLE001
            vector_exists = False
        if not vector_exists:
            raise RuntimeError("向量集合不存在，无法写入索引")
        available_fields = collection_fields(milvus, collection_name)
        vector_doc = document_row
        if allow_new_version and requested_status == "active":
            # 新版本先以 draft 落 PG 避让唯一 active 约束；紧接着会激活，
            # 因此写入向量的标量状态直接使用最终状态，避免向量层留下 draft 假象。
            vector_doc = SimpleNamespace(
                doc_group_id=document_row.doc_group_id,
                status="active",
                valid_from=document_row.valid_from,
                valid_to=document_row.valid_to,
                domain=document_row.domain,
                language=document_row.language,
            )
        for item in data:
            if "source_type" in available_fields:
                item["source_type"] = "document"
            if "embedding_model" in available_fields:
                item["embedding_model"] = inference_bindings.embedding_identity()
            if "created_at" in available_fields:
                item["created_at"] = created_at
            apply_document_vector_fields(item, vector_doc, available_fields)
        if data:
            milvus.insert(collection_name=collection_name, data=data)
            milvus.flush(collection_name=collection_name)

        # 5) 完成状态 + 同组版本激活
        await pg_service.document_update_meta_service(
            document_id=document_id,
            meta={
                "index_status": "indexed",
                "chunk_count": len(unique_chunks),
                "dedupe": meta["dedupe"],
                "indexed_at": created_at,
            },
        )
        if allow_new_version and normalize_status(status) == "active":
            await pg_service.activate_document_version(document_id, actor=user_name)
            document_row = await pg_service.document_get_service(str(document_id))
        candidates = await record_review_candidates(
            db,
            collection_id=collection_id,
            document_id=document_id,
            tenant_id=tenant_id,
            user_id=user_id,
            candidates=near,
            new_title=title,
        )
        if tenant_id is not None:
            db.add(
                PluginAudit(
                    tenant_id=tenant_id,
                    user_id=user_id,
                    profile="kb-ingest",
                    action="document_ingest",
                    target=str(document_id)[:255],
                    status="ok",
                    detail={
                        "collection_name": collection_name,
                        "database_name": database_name,
                        "chunk_count": len(unique_chunks),
                        "skipped_duplicate_chunks": skipped,
                        "review_candidates": len(candidates),
                        "sha256": digest,
                    },
                )
            )
            await db.commit()
        return {
            "document_id": str(document_id),
            "filename": title,
            "chunk_count": len(unique_chunks),
            "size_bytes": size_bytes,
            "source_available": stored_path.is_file(),
            "status": "indexed",
            "document_status": normalize_status(status),
            "dedupe": {
                **meta["dedupe"],
                "review_candidates": len(candidates),
                "near_duplicates": near,
            },
            "vector_fields": document_vector_fields(document_row),
        }
    except HTTPException:
        await cleanup()
        raise
    except ParserUnavailable:
        await cleanup()
        raise
    except Exception as exc:  # noqa: BLE001
        config_logger.error(
            "kb ingest failed for %s (%s): %s",
            title,
            type(exc).__name__,
            exc,
            exc_info=True,
        )
        await cleanup()
        # 保留异常类型给调用方归类（HTTP 映射由路由/worker 完成）
        raise
