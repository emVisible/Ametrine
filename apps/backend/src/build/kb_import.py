"""显式把 workspace 内产物导入 Ametrine 知识库（需确认、权限、去重、审计）。"""

from __future__ import annotations

import hashlib
import shutil
from pathlib import Path
from time import time
from uuid import UUID, uuid4

import anyio
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.config import doc_addr, max_upload_bytes
from src.inference import bindings as inference_bindings
from src.models import Artifact, BuildWorkspace, Collection, Database, DocumentChunk, PluginAudit
from src.relation.documents.service import DocumentService as RelationDocumentService
from src.user.permissions.service import PermissionService
from src.vector.documents.loader import LOADER_MAPPING, ParserUnavailable, process_documents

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
    database_name = (database_name or "").strip()
    collection_name = (collection_name or "").strip()
    if not database_name or not collection_name:
        raise HTTPException(status_code=422, detail="需要指定知识库与集合")
    await PermissionService(db).require_write_database(user.id, database_name)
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
    doc_dir = Path(doc_addr)
    doc_dir.mkdir(parents=True, exist_ok=True)
    document_id = uuid4()
    stored = doc_dir / f"{document_id}-{safe_filename}"
    relative_path = stored.name
    document_created = False
    try:
        await anyio.to_thread.run_sync(shutil.copyfile, source, stored)
        copy_hash = hashlib.sha256(stored.read_bytes()).hexdigest()
        if copy_hash != digest:
            stored.unlink(missing_ok=True)
            raise HTTPException(status_code=500, detail="副本写入校验失败")
        chunks, embeddings = await anyio.to_thread.run_sync(
            _parse_and_embed, str(stored), embedding_model, chunker
        )
        await pg_service.document_create_service(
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
            },
        )
        document_created = True
        created_at = int(time())
        data = []
        for chunk, embedding in zip(chunks, embeddings):
            row = await pg_service.chunk_create_service(
                doc_id=document_id, content=chunk.page_content
            )
            data.append(
                {
                    "embedding": [float(x) for x in embedding],
                    "doc_id": str(document_id),
                    "chunk_id": row.id,
                }
            )
        if milvus is not None and data:
            milvus.use_database(db_name=database_name)
            available = {
                field["name"]
                for field in milvus.describe_collection(collection_name=collection_name).get("fields", [])
            }
            for item in data:
                if "source_type" in available:
                    item["source_type"] = "document"
                if "embedding_model" in available:
                    item["embedding_model"] = inference_bindings.embedding_identity()
                if "created_at" in available:
                    item["created_at"] = created_at
            milvus.insert(collection_name=collection_name, data=data)
        await pg_service.document_update_meta_service(
            document_id=document_id,
            meta={"index_status": "indexed", "chunk_count": len(chunks)},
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
        raise
    except ParserUnavailable as exc:
        if not document_created:
            stored.unlink(missing_ok=True)
        raise HTTPException(status_code=501, detail=f"缺少解析依赖：{exc.ext}") from exc
    except Exception as exc:  # noqa: BLE001
        if not document_created:
            stored.unlink(missing_ok=True)
        raise HTTPException(
            status_code=502,
            detail=f"知识库导入失败：{type(exc).__name__}",
        ) from exc
