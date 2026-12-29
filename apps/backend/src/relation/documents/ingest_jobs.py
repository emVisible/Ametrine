"""知识库异步入库任务：入队、状态、取消/重试与 worker 执行。"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.config import doc_addr
from src.jobs.queue import claim_one, complete_row, fail_row, recover_stale
from src.middleware.logger import config_logger
from src.models import (
    Artifact,
    BuildWorkspace,
    Collection,
    Database,
    Document,
    DocumentChunk,
    KbIngestJob,
    User,
)

JOB_STATUSES = ("pending", "running", "done", "failed", "cancelled")
JOB_TYPES = ("upload", "reindex", "import", "rebuild_collection")
NON_RETRYABLE_HTTP = {400, 403, 404, 409, 413, 415, 422, 501}


def _job_can_retry(job: KbIngestJob) -> bool:
    if job.status not in ("failed", "cancelled"):
        return False
    if job.job_type != "upload":
        return True
    path = _inside_doc_addr(job.source_path)
    return path is not None and path.is_file()


def job_dict(job: KbIngestJob) -> dict:
    return {
        "id": job.id,
        "status": job.status,
        "can_retry": _job_can_retry(job),
        "job_type": job.job_type,
        "collection_id": job.collection_id,
        "document_id": str(job.document_id) if job.document_id else None,
        "filename": job.filename,
        "attempts": int(job.attempts or 0),
        "max_attempts": int(job.max_attempts or 3),
        "last_error": job.last_error,
        "result": job.result or {},
        "payload": {
            k: v
            for k, v in (job.payload or {}).items()
            if k
            in (
                "batch_id",
                "database_name",
                "collection_name",
                "source_url",
                "doc_group_id",
                "version_label",
                "status",
                "domain",
                "language",
                "valid_from",
                "valid_to",
            )
        },
        "available_at": job.available_at.isoformat() if job.available_at else None,
        "locked_at": job.locked_at.isoformat() if job.locked_at else None,
        "finished_at": job.finished_at.isoformat() if job.finished_at else None,
        "created_at": job.created_at.isoformat() if job.created_at else None,
        "updated_at": job.updated_at.isoformat() if job.updated_at else None,
    }


async def collection_tenant_id(db: AsyncSession, collection_id: int) -> int | None:
    return (
        await db.execute(
            select(Database.tenant_id)
            .join(Collection, Collection.database_id == Database.id)
            .where(Collection.id == collection_id)
        )
    ).scalar_one_or_none()


async def create_job(
    db: AsyncSession,
    *,
    collection_id: int,
    user_id: int | None,
    tenant_id: int | None,
    job_type: str,
    payload: dict,
    filename: str | None = None,
    source_path: str | None = None,
    document_id=None,
    max_attempts: int = 3,
) -> KbIngestJob:
    if job_type not in JOB_TYPES:
        raise HTTPException(status_code=422, detail=f"不支持的任务类型：{job_type}")
    job = KbIngestJob(
        id=uuid4().hex[:32],
        tenant_id=tenant_id,
        user_id=user_id,
        collection_id=collection_id,
        document_id=document_id,
        job_type=job_type,
        filename=filename,
        source_path=source_path,
        payload=payload or {},
        status="pending",
        attempts=0,
        max_attempts=max_attempts,
        available_at=datetime.now(timezone.utc),
        result={},
    )
    db.add(job)
    await db.commit()
    await db.refresh(job)
    return job


async def list_jobs(
    db: AsyncSession,
    *,
    collection_id: int | None = None,
    status: str | None = None,
    job_type: str | None = None,
    user_id: int | None = None,
    limit: int = 100,
) -> list[KbIngestJob]:
    stmt = select(KbIngestJob).order_by(KbIngestJob.created_at.desc()).limit(max(1, min(limit, 200)))
    if collection_id is not None:
        stmt = stmt.where(KbIngestJob.collection_id == collection_id)
    if status:
        stmt = stmt.where(KbIngestJob.status == status)
    if job_type:
        stmt = stmt.where(KbIngestJob.job_type == job_type)
    if user_id is not None:
        stmt = stmt.where(KbIngestJob.user_id == user_id)
    return list((await db.execute(stmt)).scalars().all())


async def get_job(db: AsyncSession, job_id: str) -> KbIngestJob | None:
    return await db.get(KbIngestJob, job_id)


def _inside_doc_addr(raw: str | None) -> Path | None:
    if not raw:
        return None
    try:
        root = Path(doc_addr).resolve()
        path = Path(raw).resolve()
        if root == path.parent:
            return path
    except OSError:
        return None
    return None


async def cancel_job(db: AsyncSession, job: KbIngestJob) -> KbIngestJob:
    if job.status in ("cancelled", "done"):
        return job
    if job.status == "running":
        raise HTTPException(status_code=409, detail="任务正在执行，无法取消；请等待完成")
    if job.status == "failed":
        job.status = "cancelled"
        job.finished_at = datetime.now(timezone.utc)
        await db.commit()
        await db.refresh(job)
        return job
    job.status = "cancelled"
    job.finished_at = datetime.now(timezone.utc)
    job.locked_at = None
    await db.commit()
    if job.job_type == "upload":
        path = _inside_doc_addr(job.source_path)
        if path is not None:
            path.unlink(missing_ok=True)
    await db.refresh(job)
    return job


async def retry_job(db: AsyncSession, job: KbIngestJob) -> KbIngestJob:
    if job.status == "pending":
        return job
    if job.status == "running":
        raise HTTPException(status_code=409, detail="任务正在执行，无法重试")
    if job.status == "done":
        return job
    if job.job_type == "upload":
        path = _inside_doc_addr(job.source_path)
        if path is None or not path.is_file():
            raise HTTPException(
                status_code=409,
                detail="原始上传暂存文件已清理，无法重试；请重新上传文件",
            )
    job.status = "pending"
    job.attempts = 0
    job.last_error = None
    job.locked_at = None
    job.finished_at = None
    job.result = {}
    job.available_at = datetime.now(timezone.utc)
    await db.commit()
    await db.refresh(job)
    return job


class _SystemPermission:
    """后台任务已获授权；执行期不再受发起人当前权限变化影响。"""

    def __init__(self, db: AsyncSession):
        from src.user.permissions.service import PermissionService  # noqa: PLC0415

        self._real = PermissionService(db)

    async def require_write_document(self, *_args, **_kwargs):
        return None

    async def _document_info(self, document_id):
        return await self._real._document_info(document_id)


async def _dispatch_job(
    db: AsyncSession,
    job: KbIngestJob,
    *,
    embedding_model,
    milvus,
) -> dict:
    payload = dict(job.payload or {})
    if job.job_type == "upload":
        from .ingest import ingest_document_file  # noqa: PLC0415
        from .service import DocumentService  # noqa: PLC0415

        stored = Path(job.source_path or "")
        if not stored.is_file():
            raise HTTPException(status_code=409, detail="待入库原文已不在磁盘上")
        collection_id = int(job.collection_id)
        database_name = str(payload.get("database_name") or "")
        collection_name = str(payload.get("collection_name") or "")
        document_id = payload.get("document_id")
        # 崩溃恢复时清掉同一 job 留下的半条文档，保证幂等重跑
        if document_id:
            try:
                old = UUID(str(document_id))
            except ValueError:
                old = None
            if old is not None:
                existing_doc = await db.get(Document, old)
                if existing_doc is not None:
                    try:
                        milvus.use_database(db_name=database_name)
                        try:
                            milvus.load_collection(collection_name=collection_name)
                        except Exception:  # noqa: BLE001
                            pass
                        milvus.delete(
                            collection_name=collection_name,
                            filter=f'doc_id == "{old}"',
                        )
                    except Exception:  # noqa: BLE001
                        pass
                    from sqlalchemy import delete  # noqa: PLC0415

                    await db.execute(delete(DocumentChunk).where(DocumentChunk.doc_id == old))
                    await db.execute(delete(Document).where(Document.id == old))
                    await db.commit()
            else:
                document_id = None
        return await ingest_document_file(
            db=db,
            pg_service=DocumentService(db),
            milvus=milvus,
            embedding_model=embedding_model,
            collection_id=collection_id,
            collection_name=collection_name,
            database_name=database_name,
            user_id=job.user_id,
            user_name=str(payload.get("uploader") or "system"),
            tenant_id=job.tenant_id,
            stored_path=stored,
            relative_path=str(payload.get("relative_path") or stored.name),
            title=str(job.filename or stored.name),
            digest=str(payload.get("sha256") or ""),
            size_bytes=int(payload.get("size_bytes") or stored.stat().st_size),
            doc_group_id=payload.get("doc_group_id"),
            version_label=payload.get("version_label"),
            status=payload.get("status") or "active",
            valid_from=payload.get("valid_from"),
            valid_to=payload.get("valid_to"),
            source_url=payload.get("source_url"),
            language=payload.get("language"),
            domain=payload.get("domain"),
            tags=payload.get("tags") or [],
            meta_extra=payload.get("meta_extra") or {},
            document_id=UUID(str(document_id)) if document_id else None,
            unlink_file_on_error=False,
        )
    if job.job_type == "reindex":
        from .controller import reindex_document  # noqa: PLC0415
        from .service import DocumentService  # noqa: PLC0415

        if job.document_id is None:
            raise HTTPException(status_code=422, detail="重建任务缺少文档 id")
        # reindex_document 只读 current_user.id 与权限检查；任务入队时已校验权限。
        result = await reindex_document(
            document_id=job.document_id,
            current_user=SimpleNamespace(id=job.user_id or 0, name="system"),
            perm_service=_SystemPermission(db),
            pg_service=DocumentService(db),
            milvus=milvus,
            embedding_model=embedding_model,
        )
        return result
    if job.job_type == "import":
        from src.build import kb_import  # noqa: PLC0415

        artifact = await db.get(Artifact, UUID(str(payload.get("artifact_id"))))
        if artifact is None:
            raise HTTPException(status_code=404, detail="产物不存在")
        workspace = await db.get(BuildWorkspace, artifact.workspace_id)
        user = await db.get(User, int(payload.get("user_id") or job.user_id or 0))
        if workspace is None or user is None:
            raise HTTPException(status_code=404, detail="产物所属项目或账号不存在")
        return await kb_import.import_artifact_to_kb(
            db,
            user,
            artifact=artifact,
            workspace=workspace,
            database_name=str(payload.get("database_name") or ""),
            collection_name=str(payload.get("collection_name") or ""),
            confirm=True,
            embedding_model=embedding_model,
            milvus=milvus,
        )
    if job.job_type == "rebuild_collection":
        from src.vector.documents.rebuild import rebuild_collection  # noqa: PLC0415

        return await rebuild_collection(
            db,
            database_name=str(payload.get("database_name") or ""),
            collection_name=str(payload.get("collection_name") or ""),
            milvus=milvus,
            embedding_model=embedding_model,
            confirm=True,
        )
    raise HTTPException(status_code=422, detail=f"未知任务类型：{job.job_type}")


async def process_claimed_job(
    db: AsyncSession,
    job: KbIngestJob,
    *,
    embedding_model,
    milvus,
) -> KbIngestJob:
    try:
        result = await _dispatch_job(
            db, job, embedding_model=embedding_model, milvus=milvus
        )
        await db.refresh(job)
        if job.status == "cancelled":
            return job
        complete_row(job)
        job.result = result or {}
        await db.commit()
        await db.refresh(job)
        return job
    except Exception as exc:  # noqa: BLE001 失败必须落到 job 状态
        try:
            await db.rollback()
        except Exception:  # noqa: BLE001
            pass
        await db.refresh(job)
        if job.status == "cancelled":
            return job
        from src.vector.documents.loader import ParserUnavailable  # noqa: PLC0415

        if (
            isinstance(exc, HTTPException)
            and exc.status_code in NON_RETRYABLE_HTTP
        ) or isinstance(exc, ParserUnavailable):
            job.attempts = job.max_attempts
            error_text = (
                f"HTTP {exc.status_code}: {exc.detail}"
                if isinstance(exc, HTTPException)
                else f"{type(exc).__name__}: {exc}"
            )
        else:
            error_text = f"{type(exc).__name__}: {exc}"
        await fail_row(db, KbIngestJob, job, error_text)
        if job.status == "failed" and job.job_type == "upload":
            path = _inside_doc_addr(job.source_path)
            if path is not None:
                path.unlink(missing_ok=True)
        return job


async def kb_ingest_worker_loop() -> None:
    from src.client import async_session, get_embedding_model, get_milvus_service  # noqa: PLC0415

    last_recover = 0.0
    while True:
        now_mono = asyncio.get_event_loop().time()
        try:
            async with async_session() as db:
                if now_mono - last_recover >= 60.0:
                    await recover_stale(db, KbIngestJob, stale_seconds=300)
                    last_recover = now_mono
                job = await claim_one(db, KbIngestJob)
                if job is None:
                    await asyncio.sleep(1.0)
                    continue
                try:
                    embedding_model = get_embedding_model()
                    milvus = await get_milvus_service()
                except Exception as exc:  # noqa: BLE001 依赖不可用保留重试
                    try:
                        await db.refresh(job)
                        if job.status != "cancelled":
                            await fail_row(db, KbIngestJob, job, f"{type(exc).__name__}: {exc}")
                    except Exception:  # noqa: BLE001
                        config_logger.warning("kb ingest fail_row failed: %s", type(exc).__name__)
                    await asyncio.sleep(1.0)
                    continue
                await process_claimed_job(
                    db, job, embedding_model=embedding_model, milvus=milvus
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 worker 循环不能因单次异常退出
            config_logger.warning("kb ingest worker loop error: %s: %s", type(exc).__name__, exc)
            await asyncio.sleep(1.0)
