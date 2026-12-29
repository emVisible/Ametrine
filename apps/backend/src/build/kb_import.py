"""显式把 workspace 内产物导入 Ametrine 知识库（需确认、权限、去重、审计）。"""

from __future__ import annotations

import hashlib
import shutil
from pathlib import Path
from time import time
from uuid import UUID, uuid4

import anyio
from fastapi import HTTPException
from pymilvus.exceptions import MilvusException
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.config import doc_addr, max_upload_bytes
from src.inference import bindings as inference_bindings
from src.middleware.logger import config_logger
from src.models import Artifact, BuildWorkspace, Collection, Database, Document, DocumentChunk, PluginAudit
from src.relation.documents.service import DocumentService as RelationDocumentService
from src.relation.documents.dedupe import (
    detect_near_duplicates,
    document_duplicate_info,
    existing_chunk_hashes,
    record_review_candidates,
)
from src.relation.documents.versioning import chunk_content_hash, normalized_text_hash
from src.user.permissions.service import PermissionService
from src.vector.documents.loader import LOADER_MAPPING, ParserUnavailable, process_documents
from src.vector.documents.metadata import apply_document_vector_fields
from src.vector.errors import MilvusServiceUnavailable

from . import files


def _parse_and_embed(file_path: str, embedding_model, chunker=None):
    if chunker is not None:
        return chunker(file_path)
    chunks = process_documents(is_multiple=False, file_path=file_path)
    embeddings = embedding_model.embed_documents([c.page_content for c in chunks])
    return chunks, embeddings


async def import_artifact_to_kb(
    db: AsyncSession,
    user,
    *,
    artifact: Artifact,
    workspace: BuildWorkspace,
    database_name: str,
    collection_name: str,
    confirm: bool,
    embedding_model,
    milvus,
    chunker=None,
) -> dict:
    if confirm is not True:
        raise HTTPException(status_code=422, detail="导入知识库需要用户确认")
    if getattr(artifact, "deleted_at", None) is not None:
        raise HTTPException(status_code=404, detail="产物已移入回收站，请先恢复")
    database_name = (database_name or "").strip()
    collection_name = (collection_name or "").strip()
    if not database_name or not collection_name:
        raise HTTPException(status_code=422, detail="需要指定知识库与集合")
    perm = PermissionService(db)
    await perm.require_write_database(user.id, database_name)
    row = (
        await db.execute(
            select(Collection, Database.name)
            .join(Database, Database.id == Collection.database_id)
            .where(Collection.name == collection_name)
        )
    ).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Collection not found")
    collection, owner_db = row
    if owner_db != database_name:
        raise HTTPException(
            status_code=409,
            detail=f"集合 {collection_name} 属于知识库 {owner_db}",
        )
    await perm.require_write_source(user.id, database_name, collection_name)
    try:
        source = files.resolve_workspace_file(workspace, artifact.path)
    except files.WorkspaceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    safe_filename = source.name
    extension = source.suffix.lower()
    if extension not in LOADER_MAPPING:
        raise HTTPException(
            status_code=415,
            detail=f"不支持的文件类型「{extension or '无扩展名'}」。可接受：{' '.join(sorted(LOADER_MAPPING))}",
        )
    size = source.stat().st_size
    if size > max_upload_bytes:
        raise HTTPException(
            status_code=413,
            detail=f"文件超过上限 {max_upload_bytes // (1024 * 1024)} MB",
        )
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    pg_service = RelationDocumentService(db)
    duplicate = await pg_service.document_find_by_digest(collection.id, digest)
    if duplicate:
        raise HTTPException(
            status_code=409,
            detail=f"该文件已存在于集合 {collection_name}（{duplicate}）",
        )
    # 向量库探活与集合字段读取放在任何落盘/写 PG 之前：Milvus 没启动时这里就
    # 以 503 结束，不复制文件、不写 Document/Chunk，也不留下半条导入记录。
    available: set[str] = set()
    if milvus is not None:
        try:
            milvus.use_database(db_name=database_name)
            available = {
                field["name"]
                for field in milvus.describe_collection(collection_name=collection_name).get(
                    "fields", []
                )
            }
        except MilvusServiceUnavailable as exc:
            raise HTTPException(
                status_code=503,
                detail=f"{exc} 本次导入未写入知识库。",
            ) from exc
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(
                status_code=502,
                detail=(
                    f"向量库集合 {database_name}/{collection_name} 不可访问或尚未在 Milvus 中创建"
                    f"（{type(exc).__name__}）；本次导入未写入知识库。"
                ),
            ) from exc
    doc_dir = Path(doc_addr)
    doc_dir.mkdir(parents=True, exist_ok=True)
    document_id = uuid4()
    stored: Path | None = None
    document_created = False

    async def cleanup_partial() -> None:
        nonlocal document_created
        if stored is not None:
            stored.unlink(missing_ok=True)
        try:
            await db.rollback()
        except Exception:  # noqa: BLE001
            pass
        if document_created:
            try:
                # DocumentChunk 没有数据库级 ON DELETE CASCADE，先删分块再删文档。
                await db.execute(
                    delete(DocumentChunk).where(DocumentChunk.doc_id == document_id)
                )
                await db.execute(delete(Document).where(Document.id == document_id))
                await db.commit()
            except Exception as cleanup_exc:  # noqa: BLE001
                await db.rollback()
                config_logger.error(
                    "kb_import cleanup failed for document %s: %s",
                    document_id,
                    cleanup_exc,
                )
            document_created = False

    try:
        stored = doc_dir / f"{document_id}-{safe_filename}"
        relative_path = stored.name
        await anyio.to_thread.run_sync(shutil.copyfile, source, stored)
        copy_hash = hashlib.sha256(stored.read_bytes()).hexdigest()
        if copy_hash != digest:
            stored.unlink(missing_ok=True)
            stored = None
            raise HTTPException(status_code=500, detail="副本写入校验失败")
        chunks, embeddings = await anyio.to_thread.run_sync(
            _parse_and_embed, str(stored), embedding_model, chunker
        )
        if len(chunks) != len(embeddings):
            raise HTTPException(status_code=500, detail="分块数量与向量数量不一致")
        normalized_hash = normalized_text_hash("\n".join(c.page_content for c in chunks))
        dup = await document_duplicate_info(
            db,
            collection.id,
            sha256=digest,
            normalized_hash=normalized_hash,
            exclude_document_id=document_id,
        )
        if dup.get("same_collection_normalized") is not None:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"该内容已存在于集合 {collection_name}"
                    f"（{dup['same_collection_normalized'].title}）"
                ),
            )
        existing_hashes = await existing_chunk_hashes(db, collection.id)
        seen_hashes = set(existing_hashes)
        unique_chunks = []
        unique_embeddings = []
        chunk_hashes = []
        skipped_chunks = 0
        for chunk, embedding in zip(chunks, embeddings):
            c_hash = chunk_content_hash(chunk.page_content)
            if c_hash in seen_hashes:
                skipped_chunks += 1
                continue
            seen_hashes.add(c_hash)
            unique_chunks.append(chunk)
            unique_embeddings.append(embedding)
            chunk_hashes.append(c_hash)
        if not unique_chunks:
            raise HTTPException(status_code=409, detail="文档分块与集合内已有内容完全重复")
        near = await detect_near_duplicates(
            db,
            collection.id,
            chunks,
            exclude_document_id=document_id,
            threshold=0.82,
        )
        cross_hint = [
            {"document_id": str(item.id), "title": item.title}
            for item in dup.get("cross_collection") or []
        ]
        chunks, embeddings = unique_chunks, unique_embeddings
        document_row = await pg_service.document_create_service(
            id=document_id,
            title=safe_filename,
            uploader=user.name,
            collection_id=collection.id,
            meta={
                "source": str((chunks[0].metadata or {}).get("source", "")) if chunks else "",
                "stored_path": relative_path,
                "sha256": digest,
                "size_bytes": size,
                "index_status": "pending",
                "embedding_model": inference_bindings.embedding_identity(),
                "imported_from_build_artifact": str(artifact.id),
                "dedupe": {
                    "chunks_total": skipped_chunks + len(chunks),
                    "chunks_indexed": len(chunks),
                    "chunks_skipped_duplicate": skipped_chunks,
                    "cross_collection_matches": cross_hint,
                },
            },
            normalized_hash=normalized_hash,
            source_url=str(artifact.path or ""),
        )
        document_created = True
        created_at = int(time())
        data = []
        for index, (chunk, embedding, c_hash) in enumerate(
            zip(chunks, embeddings, chunk_hashes)
        ):
            chunk_meta = chunk.metadata or {}
            row = await pg_service.chunk_create_service(
                doc_id=document_id,
                content=chunk.page_content,
                section_path=chunk_meta.get("section_path"),
                ordinal=int(chunk_meta.get("ordinal", index)),
                page=chunk_meta.get("page"),
                content_hash=c_hash,
            )
            data.append(
                {
                    "embedding": [float(x) for x in embedding],
                    "doc_id": str(document_id),
                    "chunk_id": row.id,
                }
            )
        if milvus is not None and data:
            for item in data:
                if "source_type" in available:
                    item["source_type"] = "document"
                if "embedding_model" in available:
                    item["embedding_model"] = inference_bindings.embedding_identity()
                if "created_at" in available:
                    item["created_at"] = created_at
                apply_document_vector_fields(item, document_row, available)
            milvus.insert(collection_name=collection_name, data=data)
        await pg_service.document_update_meta_service(
            document_id=document_id,
            meta={"index_status": "indexed", "chunk_count": len(chunks)},
        )
        review_rows = await record_review_candidates(
            db,
            collection_id=collection.id,
            document_id=document_id,
            tenant_id=getattr(user, "tenant_id", None),
            user_id=getattr(user, "id", None),
            candidates=near,
            new_title=safe_filename,
        )
        artifact.kb_document_id = document_id
        artifact.meta = {
            **(artifact.meta or {}),
            "kb_database": database_name,
            "kb_collection": collection_name,
        }
        db.add(
            PluginAudit(
                tenant_id=user.tenant_id,
                user_id=user.id,
                profile="build-kb-import",
                action="kb_import",
                target=str(artifact.id)[:255],
                status="ok",
                detail={
                    "artifact_id": str(artifact.id),
                    "document_id": str(document_id),
                    "database_name": database_name,
                    "collection_name": collection_name,
                    "sha256": digest,
                    "size_bytes": size,
                    "chunk_count": len(chunks),
                },
            )
        )
        await db.commit()
        return {
            "ok": True,
            "artifact_id": str(artifact.id),
            "document_id": str(document_id),
            "chunk_count": len(chunks),
            "database_name": database_name,
            "collection_name": collection_name,
        }
    except HTTPException:
        await cleanup_partial()
        raise
    except ParserUnavailable as exc:
        await cleanup_partial()
        raise HTTPException(status_code=501, detail=f"缺少解析依赖：{exc.ext}") from exc
    except MilvusServiceUnavailable as exc:
        await cleanup_partial()
        raise HTTPException(
            status_code=503, detail=f"{exc} 本次导入未写入知识库。"
        ) from exc
    except MilvusException as exc:
        await cleanup_partial()
        raise HTTPException(
            status_code=502,
            detail=f"知识库导入失败：向量库写入失败（{type(exc).__name__}），未留下导入记录",
        ) from exc
    except Exception as exc:  # noqa: BLE001
        await cleanup_partial()
        raise HTTPException(
            status_code=502,
            detail=f"知识库导入失败：{type(exc).__name__}，未留下导入记录",
        ) from exc
    except BaseException:
        with anyio.CancelScope(shield=True):
            await cleanup_partial()
        raise
