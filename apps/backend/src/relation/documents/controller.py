# src/relation/documents/controller.py
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from time import time
from typing import Literal
from uuid import UUID, uuid4

import anyio

from fastapi import (
    APIRouter,
    Body,
    Depends,
    File,
    Form,
    HTTPException,
    UploadFile,
)
from pydantic import BaseModel
from pymilvus import MilvusClient
from sqlalchemy import select
from sqlalchemy.orm import aliased
from src.client import get_embedding_model, get_milvus_service
from src.config import doc_addr, max_upload_bytes
from src.inference import bindings as inference_bindings
from src.inference import usage as inference_usage
from src.llm.service import LLMService, get_llm_service
from src.middleware.logger import config_logger
from src.middleware.tags import ControllerTag
from src.models import Document, KbIngestJob, KbReviewCandidate, PluginAudit
from src.relation.collections.service import CollectionService, get_collection_service
from src.relation.databases.service import DatabaseService, get_database_service
from src.user.auth.service import get_current_user, is_admin
from src.user.permissions.service import PermissionService, get_permission_service
from src.utils.other import use_vector_database
from src.vector.documents.service import (
    DocumentService as VectorDocumentService,
    get_document_service as get_vector_document_service,
)
from src.vector.documents.loader import LOADER_MAPPING, ParserUnavailable, process_documents
from src.vector.documents.metadata import apply_document_vector_fields
from src.retrieval.service import RetrievalService
from .service import DocumentService, get_document_service
from .versioning import DocumentFilter, normalized_text_hash, version_snapshot

route_document = APIRouter(prefix="/document", tags=[ControllerTag.relation_db])

# 扩展名走**白名单**，而且白名单直接取自解析器真正认识的类型（LOADER_MAPPING）：
# 列一份解析器不支持的类型等于对外承诺了一个会在后台失败的能力。
_ALLOWED_EXTENSIONS = frozenset(LOADER_MAPPING)
_CHUNK = 64 * 1024


def _parse_and_embed(file_path: str, embedding_model):
    """解析 + 逐块嵌入，**同步**函数，只能从 `anyio.to_thread.run_sync` 里调。

    合成一个函数而不是分两次进线程，是因为解析本身也是阻塞的（unstructured 要真的读文件、
    跑正则与切分），分两次等于把循环冻两回，而中间那次还没有任何进展可报告。
    """
    chunks = process_documents(is_multiple=False, file_path=file_path)
    embeddings = embedding_model.embed_documents([c.page_content for c in chunks])
    return chunks, embeddings

# 写入路径的失败语义**只有一份**，上传与重建共用（两者是同一件事的两次入口：一份原文 → 一套分块与向量）。
# 不写进 OpenAPI 的失败码等于没写：客户端按 spec 生成的错误分支里只有 422，
# 而真实世界里 409/415/501/502 的处置方式完全不同（重传 / 换类型 / 装依赖 / 等模型）。
_INGEST_FAILURE_RESPONSES = {
    401: {"description": "未登录"},
    403: {"description": "对该知识库没有写权限"},
    404: {"description": "库 / 集合 / 文档不存在"},
    409: {"description": "内容重复（上传）；原文已不在磁盘上，无法重做（重建）"},
    413: {"description": "超过 MAX_UPLOAD_BYTES"},
    415: {"description": "扩展名不在解析白名单里"},
    501: {"description": "白名单里有这个类型，但这套部署缺解析依赖（detail 点名缺什么）"},
    502: {"description": "embedding 模型或向量库不可用（上游故障，不是解析失败）"},
}


class _TooLarge(Exception):
    """流式落盘时越过了 MAX_UPLOAD_BYTES。单独一个类型，好和别的失败分开报。"""


def _resolve_stored_path(stored: str | None) -> Path | None:
    """把 meta.stored_path 解析成一个真实路径。

    新数据存的是相对 DOC_ADDR 的路径；旧数据存的是当时的绝对路径，
    换目录或换机器就整体失效（本机 6 篇文档正是这样：路径在、文件不在）。
    所以绝对路径解析不到时，再按文件名到 DOC_ADDR 下试一次。
    """
    if not stored:
        return None
    candidate = Path(stored)
    if candidate.is_absolute():
        if candidate.is_file():
            return candidate
        candidate = Path(doc_addr) / candidate.name
    else:
        candidate = Path(doc_addr) / candidate
    return candidate if candidate.is_file() else None


def _doc_readmodel(document) -> dict:
    """文档的对外形状：ORM 字段 + 派生的 `source_available`，并且把异常原文摘掉。

    `source_available` 每次现算，不存列 —— 存了就必须靠某个写入方记得更新它，
    而这正是 token 用量那两个死列的成因（R1）。
    `meta.index_error` 里是历史失败留下的 `str(e)`，连接串与绝对路径都可能在其中，
    而它会被 /all 与 /get 原样发给客户端（R5）：这里换成类型名，细节只在日志里。
    """
    meta = dict(document.meta or {})
    error = meta.pop("index_error", None)
    if error and "index_error_type" not in meta:
        meta["index_error_type"] = _error_type_hint(error)
    resolved = _resolve_stored_path(meta.get("stored_path"))
    return {
        "id": str(document.id),
        "title": document.title,
        "uploader": document.uploader,
        "created_at": document.created_at,
        "collection_id": document.collection_id,
        "inherit_acl": bool(document.inherit_acl),
        "meta": meta,
        **version_snapshot(document),
        # 原文丢了就意味着这篇永远无法重新切分或换模型重索引，
        # 界面必须能看出来，而不是等用户点「重建」才发现。
        "source_available": resolved is not None,
    }


async def _document_payload(
    document, user_id: int, perm_service: PermissionService, *, pending: int = 0
) -> dict:
    data = _doc_readmodel(document)
    can_write = await perm_service.can_access_document(
        user_id, document.id, require_write=True
    )
    can_manage = await perm_service.can_access_document(
        user_id, document.id, permission="manage"
    )
    data["can_write"] = can_write
    data["can_manage"] = can_manage
    data["acl_pending_review"] = pending if can_manage else 0
    return data


async def _chunk_payload(chunk, user_id: int, perm_service: PermissionService) -> dict:
    doc_id = chunk.doc_id
    chunk_id = int(chunk.id)
    return {
        "id": chunk_id,
        "doc_id": str(doc_id),
        "content": chunk.content,
        "enabled": bool(chunk.enabled),
        "inherit_acl": bool(chunk.inherit_acl),
        "acl_anchor": dict(chunk.acl_anchor or {}),
        "section_path": getattr(chunk, "section_path", None),
        "ordinal": getattr(chunk, "ordinal", None),
        "page": getattr(chunk, "page", None),
        "content_hash": getattr(chunk, "content_hash", None),
        "can_write": await perm_service.can_access_chunk(
            user_id, doc_id, chunk_id, require_write=True
        ),
        "can_manage": await perm_service.can_access_chunk(
            user_id, doc_id, chunk_id, permission="manage"
        ),
    }


def _error_type_hint(raw: str) -> str:
    """从历史遗留的异常文本里只取类型名（形如 `ValueError: xxx` / 纯消息）。"""
    head = str(raw).split("\n", 1)[0]
    token = head.split(":", 1)[0].strip()
    return token if token[:1].isupper() and token.isidentifier() else "error"


# 「可直接重试」这句安慰以前是按异常**类型**说的：只要 Milvus 抛 MilvusException 就劝人重试。
# 实测到一个不会自愈的例子：一个被错归到别的库的文档，删除永远回 502，
# 而真因是向量侧根本没有那个集合 —— 重试一百次也不会把它变出来。
# 这句话该不该说，必须由失败原因决定，不能由它的类别决定。
_UNRECOVERABLE_HINTS = (
    "collection not exist",
    "collection not found",
    "can't find collection",
    "invalid collection name",
    "database not exist",
    "database not found",
)


def _vector_delete_advice(exc: BaseException, untouched: str) -> str:
    """向量删除失败时该说什么：能重试就明说，重试不了的要把「为什么重试不了」讲出来。"""
    haystack = str(exc).lower()
    if any(h in haystack for h in _UNRECOVERABLE_HINTS):
        return (
            f"{untouched}，但**重试不会让它成功**：向量侧没有那个集合/库。"
            "这行的归属与向量库已经不一致（多半是它当初被写进了另一个知识库名下），"
            "需要人工核对它的 database_name 与 collection_name"
        )
    return f"{untouched}，PG 记录完整，可以直接重试"


def _ensure_loaded(milvus, collection_name: str) -> None:
    """删向量之前先把集合装载起来。

    Milvus 的 `delete` 要求集合处于 loaded 状态，否则回
    `MilvusException: collection not loaded[collection=…]`。检索那条路在
    `vector/documents/service.py:68` 已经做了 `load_collection`（幂等，实测约 8 ms），
    而删除路径没有 —— 后果是**服务重启之后、任何没被最近一次检索碰过的知识库都删不掉文档**，
    而界面还会说「可直接重试」，重试一万次也不会好，因为缺的不是重试而是一次装载。
    （本机实测：删一篇刚上传的 EPUB 就 502，原文与 PG 行都留在原地。）
    """
    try:
        milvus.load_collection(collection_name=collection_name)
    except Exception as exc:  # noqa: BLE001
        # 装载失败不改变「删除会怎么做」：让它照原样去 delete，
        # 真正的失败由下面的 except 如实报出去，而不是在这里换一种说法。
        config_logger.warning("load_collection(%s) 失败，继续尝试删除：%s",
                              collection_name, str(exc)[:160])


# ═══════════════════════════════════════════
# 查询接口（只读 PG）
# ═══════════════════════════════════════════


async def _readable_database_ids(
    current_user, perm_service: PermissionService
) -> list[int]:
    """当前用户可读的库 id；管理员拿到的是全量，所以这条路对两种身份都只有一份语义。"""
    return [db["id"] for db in await perm_service.get_accessible_databases(current_user.id)]


@route_document.get("/all", summary="获取所有Document（限可读库）")
async def all_documents(
    current_user=Depends(get_current_user),
    perm_service: PermissionService = Depends(get_permission_service),
    service: DocumentService = Depends(get_document_service),
):
    # 这四个只读路由原先挂在「登录后就放行」下面，没有任何库级判断：
    # 换一个大一点的 document_id / doc_id 就能读到别人知识库的清单和全文，
    # 而 /relation/document/all 直接把全租户的文档一次性倒给任何人。
    # 知识库控制台对所有登录用户开放，所以按可读库过滤，而不是整条只留给管理员。
    visible_collections = await perm_service.accessible_collection_ids(current_user.id)
    if not visible_collections:
        return []
    documents = await service.document_get_all_by_collections_service(visible_collections)
    visible = await perm_service.filter_documents(current_user.id, documents)
    pending = await service.pending_review_count_by_document([doc.id for doc in visible])
    payload = []
    for document in visible:
        payload.append(
            await _document_payload(
                document,
                current_user.id,
                perm_service,
                pending=pending.get(str(document.id), 0),
            )
        )
    return payload


@route_document.get("/collection", summary="获取指定Collection下的Documents（限可读库）")
async def get_specific(
    collection_id: int,
    current_user=Depends(get_current_user),
    perm_service: PermissionService = Depends(get_permission_service),
    service: DocumentService = Depends(get_document_service),
):
    if not await perm_service.can_access_collection_by_id(current_user.id, collection_id):
        raise HTTPException(status_code=403, detail="您无权访问该集合")
    documents = await service.document_get_by_collection_service(
        collection_id=collection_id, database_ids=None
    )
    visible = await perm_service.filter_documents(current_user.id, documents)
    pending = await service.pending_review_count_by_document([doc.id for doc in visible])
    payload = []
    for document in visible:
        payload.append(
            await _document_payload(
                document,
                current_user.id,
                perm_service,
                pending=pending.get(str(document.id), 0),
            )
        )
    return payload


@route_document.get("/chunk/stats", summary="集合内每个文档的分块计数")
async def chunk_stats(
    collection_id: int,
    current_user=Depends(get_current_user),
    perm_service: PermissionService = Depends(get_permission_service),
    service: DocumentService = Depends(get_document_service),
):
    """(总块数, 参与检索的块数) 现算，不读 document.meta.chunk_count。

    那个字段是上传时写死的一次性数字：删掉一块之后它不会自己变小，
    界面要是信它，就会长期显示一个没人核对过的计数。
    """
    located = await service.collection_locate_service(collection_id=collection_id)
    await perm_service.require_read_collection(
        current_user.id, located["collection_name"]
    )
    docs = await service.document_get_by_collection_service(
        collection_id=collection_id, database_ids=None
    )
    visible_docs = await perm_service.filter_documents(current_user.id, docs)
    visible_ids = {str(doc.id) for doc in visible_docs}
    stats = await service.chunk_stats_by_collection_service(collection_id=collection_id)
    stats = {doc_id: dict(counts) for doc_id, counts in stats.items() if doc_id in visible_ids}
    # 独立分块不随文档可读而暴露计数：只从可见文档的统计里扣掉不可读的独立分块
    acl_rows = await service.chunk_acl_rows_by_collection_service(collection_id)
    for doc_id, chunk_id, enabled, inherit in acl_rows:
        if bool(inherit) or str(doc_id) not in visible_ids:
            continue
        if await perm_service.can_access_chunk(current_user.id, doc_id, int(chunk_id)):
            continue
        entry = stats.get(str(doc_id))
        if entry is None:
            continue
        entry["total"] = max(0, int(entry.get("total") or 0) - 1)
        if enabled:
            entry["enabled"] = max(0, int(entry.get("enabled") or 0) - 1)
    return stats


@route_document.get("/get", summary="获取Document详情")
async def get(
    document_id: str,
    current_user=Depends(get_current_user),
    perm_service: PermissionService = Depends(get_permission_service),
    service: DocumentService = Depends(get_document_service),
):
    if not await perm_service.can_access_document(current_user.id, document_id):
        raise HTTPException(status_code=403, detail="您无权访问该文档所属知识库")
    document = await service.document_get_service(document_id=document_id)
    if document is None:
        return None
    pending = await service.pending_review_count_by_document([document.id])
    return await _document_payload(
        document,
        current_user.id,
        perm_service,
        pending=pending.get(str(document.id), 0),
    )


@route_document.get("/chunk", summary="获取Document的所有Chunks")
async def get_chunks(
    doc_id: str,
    current_user=Depends(get_current_user),
    perm_service: PermissionService = Depends(get_permission_service),
    service: DocumentService = Depends(get_document_service),
):
    # 返回的行带 enabled 字段：停用中的分块也要能列出来，否则没法再把它打开。
    # 独立/受限分块（inherit_acl=False）不随文档可读而暴露；租户管理员可见全部。
    if not await perm_service.can_access_document(current_user.id, doc_id):
        raise HTTPException(status_code=403, detail="您无权访问该文档所属知识库")
    chunks = await service.chunk_get_by_document_service(doc_id=doc_id)
    visible = await perm_service.filter_chunks(current_user.id, chunks)
    return [
        await _chunk_payload(chunk, current_user.id, perm_service)
        for chunk in visible
    ]


# ═══════════════════════════════════════════
# 上传接口（PG → Milvus）
# ═══════════════════════════════════════════

def _collection_fields(milvus: MilvusClient, collection_name: str) -> set[str]:
    collection = milvus.describe_collection(collection_name=collection_name)
    return {field["name"] for field in collection.get("fields", [])}


async def _stage_upload_stream(file: UploadFile, destination: Path) -> tuple[str, int]:
    """流式落盘并边写边算 sha256；超过上限抛 _TooLarge。"""
    hasher = sha256()
    written = 0
    with open(destination, "wb") as sink:
        while chunk := await file.read(_CHUNK):
            written += len(chunk)
            if written > max_upload_bytes:
                raise _TooLarge()
            hasher.update(chunk)
            sink.write(chunk)
    digest = hasher.hexdigest()
    readback = destination.read_bytes()
    if len(readback) != written or sha256(readback).hexdigest() != digest:
        raise RuntimeError("写入校验失败：盘上内容与收到的字节不一致")
    return digest, written


def _extension_not_supported(extension: str) -> HTTPException:
    return HTTPException(
        status_code=415,
        detail=(
            f"不支持的文件类型「{extension or '无扩展名'}」。可接受："
            + " ".join(sorted(_ALLOWED_EXTENSIONS))
        ),
    )


@route_document.post(
    "/upload",
    summary="上传文档（PG → Milvus 同步；兼容入口）",
    responses=_INGEST_FAILURE_RESPONSES,
)
async def upload_document(
    collection_name: str = Form(...),
    database_name: str = Form(default="default"),
    file: UploadFile = File(...),
    doc_group_id: str | None = Form(default=None),
    version_label: str | None = Form(default=None),
    valid_from: str | None = Form(default=None),
    valid_to: str | None = Form(default=None),
    source_url: str | None = Form(default=None),
    language: str | None = Form(default=None),
    domain: str | None = Form(default=None),
    tags: str | None = Form(default=None),
    current_user=Depends(get_current_user),
    perm_service: PermissionService = Depends(get_permission_service),
    pg_service: DocumentService = Depends(get_document_service),
    collection_service: CollectionService = Depends(get_collection_service),
    milvus: MilvusClient = Depends(get_milvus_service),
    embedding_model=Depends(get_embedding_model),
):
    await perm_service.require_write_collection(current_user.id, collection_name)
    inference_usage.enter(user_id=current_user.id)

    safe_filename = Path(file.filename or "upload.bin").name
    extension = Path(safe_filename).suffix.lower()
    if extension not in _ALLOWED_EXTENSIONS:
        raise _extension_not_supported(extension)

    collection = await collection_service.collection_get_service(name=collection_name)
    if not collection:
        raise HTTPException(status_code=404, detail="Collection not found in PG")
    owner = await collection_service.collection_database_name_service(name=collection_name)
    if owner and owner != database_name:
        raise HTTPException(
            status_code=409,
            detail=(
                f"集合「{collection_name}」属于知识库「{owner}」，不在「{database_name}」里。"
                "集合名目前是全局唯一的（不是每库一套命名空间），"
                "请改用别的集合名，或把请求的库改成它真正所属的那个。"
            ),
        )

    from .ingest import ingest_document_file  # noqa: PLC0415
    from .ingest_jobs import collection_tenant_id  # noqa: PLC0415

    doc_dir = Path(doc_addr)
    doc_dir.mkdir(parents=True, exist_ok=True)
    document_id = uuid4()
    tmp_path = doc_dir / f"{document_id}-{safe_filename}"
    try:
        digest, written = await _stage_upload_stream(file, tmp_path)
    except _TooLarge:
        tmp_path.unlink(missing_ok=True)
        raise HTTPException(
            status_code=413,
            detail=f"文件超过上限 {max_upload_bytes // (1024 * 1024)} MB",
        )
    except Exception as exc:  # noqa: BLE001
        tmp_path.unlink(missing_ok=True)
        config_logger.error(
            "document upload staging failed for %s (%s): %s",
            safe_filename,
            type(exc).__name__,
            exc,
            exc_info=True,
        )
        raise HTTPException(
            status_code=500,
            detail=f"文档写入失败：{type(exc).__name__}，详情见服务端日志 ametrine.log",
        )

    try:
        tenant_id = await collection_tenant_id(pg_service.relation_db, collection.id)
        return await ingest_document_file(
            db=pg_service.relation_db,
            pg_service=pg_service,
            milvus=milvus,
            embedding_model=embedding_model,
            collection_id=collection.id,
            collection_name=collection_name,
            database_name=database_name,
            user_id=current_user.id,
            user_name=current_user.name,
            tenant_id=tenant_id,
            stored_path=tmp_path,
            relative_path=tmp_path.name,
            title=safe_filename,
            digest=digest,
            size_bytes=written,
            doc_group_id=doc_group_id,
            version_label=version_label,
            valid_from=valid_from,
            valid_to=valid_to,
            source_url=source_url,
            language=language,
            domain=domain,
            tags=[part.strip() for part in (tags or "").split(",") if part.strip()],
            document_id=document_id,
            unlink_file_on_error=True,
        )
    except HTTPException:
        raise
    except ParserUnavailable as e:
        config_logger.error("document parser unavailable for %s: %s", safe_filename, e)
        tmp_path.unlink(missing_ok=True)
        raise HTTPException(
            status_code=501,
            detail=(
                f"{e.ext} 已被支持，但这套部署缺少解析它所需的依赖：{e.hint}。"
                "未写入任何数据。"
            ),
        )
    except Exception as e:  # noqa: BLE001
        config_logger.error(
            "document upload failed for %s (%s): %s",
            safe_filename,
            type(e).__name__,
            e,
            exc_info=True,
        )
        tmp_path.unlink(missing_ok=True)
        upstream = isinstance(e, (RuntimeError, ConnectionError, OSError))
        raise HTTPException(
            status_code=502 if upstream else 500,
            detail=f"文档索引失败：{type(e).__name__}，详情见服务端日志 ametrine.log",
        )


@route_document.post(
    "/{document_id}/reindex",
    summary="重建单篇文档的分块与向量（需重新上传才能救回的除外）",
    responses=_INGEST_FAILURE_RESPONSES,
)
async def reindex_document(
    document_id: UUID,
    current_user=Depends(get_current_user),
    perm_service: PermissionService = Depends(get_permission_service),
    pg_service: DocumentService = Depends(get_document_service),
    milvus: MilvusClient = Depends(get_milvus_service),
    # 入库只需要 embedding 句柄，不需要整个 LLMService —— 后者会把 get_tokenizer 一起拖进来：
    # 分词器不可用时（本机实测：HF 不可达，重试 5 次约 23 秒后抛错）依赖解析阶段就直接 500，
    # 于是白名单 415、超限 413、重复 409、缺解析器 501 一条都到不了，
    # 而每个请求都要重新付一次下载重试。切分与向量化本就与聊天分词器无关（同 707 行的召回测试）。
    embedding_model=Depends(get_embedding_model),
):
    """把一篇已入库的文档按**当前**的切分与 embedding 配置重做一遍。

    为什么这是这一整个方向里最要紧的一个端点：换 chunk 参数、改中文断句、
    换 embedding 模型，过去都没有出路 —— 旧数据只能停在原地，
    而「换模型」还会让新旧向量不可比（§5.2(c)）。没有它，其它一切改进都落不到已有知识上。

    顺序刻意是**先加后 retirement**：新分块与新向量先写完，确认成功之后才删旧的。
    反过来会在「Milvus 删完、新向量没写进去」之间留下一个**召回为零**的窗口，
    而那正是重建最不该造成的后果 —— 让库比重建前更空。
    """
    located = await pg_service.document_locate_service(document_id=document_id)
    await perm_service.require_write_document(current_user.id, str(document_id))
    inference_usage.enter(user_id=current_user.id)

    stored = _resolve_stored_path(located["stored_path"])
    document_row = await pg_service.document_get_service(document_id=document_id)
    old_digest = ((document_row.meta if document_row else None) or {}).get("sha256")
    # 无论当初存的是绝对路径还是文件名，重写时一律归一成相对 DOC_ADDR 的路径
    try:
        relative_stored = str(stored.relative_to(Path(doc_addr))) if stored else None
    except ValueError:
        relative_stored = stored.name if stored else None
    if stored is None:
        # 这是本机现在对全部 6 篇文档的真实回答：原文不在盘上，谁都没法重做它。
        # 绝不能静默跳过或回 200 —— 那样用户会以为重建成功了，而库里的分块一个字节都没变。
        raise HTTPException(
            status_code=409,
            detail=(
                f"《{located['title']}》的原文已不在磁盘上（记录里的路径是 "
                f"{located['stored_path'] or '(空)'}）。"
                "分块与向量是它唯一的副本，因此无法重新切分或换模型重索引 —— "
                "要恢复可重建性，请重新上传原件。"
            ),
        )

    # 解析与向量化放在任何写入之前：模型没加载时这里就抛，
    # 于是「失败但把库改坏」这条路径从结构上不存在。
    contents = stored.read_bytes()
    digest = sha256(contents).hexdigest()
    try:
        chunks, embeddings = await anyio.to_thread.run_sync(
            _parse_and_embed, str(stored), embedding_model
        )
    except HTTPException:
        raise
    except ParserUnavailable as e:
        # 依赖缺口要如实说出来并给 501：这不是上游服务挂了（502），
        # 也不是代码 bug（500），而是这套部署没装解析器 —— 修法完全不同。
        config_logger.error("reindex parser unavailable for %s: %s", document_id, e)
        raise HTTPException(
            status_code=501,
            detail=(
                f"重建没能开始：{e.hint}。"
                "库里的分块与向量都还是原来那一套，未做任何改动。"
            ),
        )
    except Exception as exc:  # noqa: BLE001
        config_logger.error(
            "reindex failed while preparing %s (%s): %s",
            document_id,
            type(exc).__name__,
            exc,
            exc_info=True,
        )
        raise HTTPException(
            status_code=502,
            detail=(
                f"重建没能开始：{type(exc).__name__}。"
                "库里的分块与向量都还是原来那一套，未做任何改动；修好模型/解析器后直接重试。"
            ),
        )

    if len(chunks) != len(embeddings):
        raise HTTPException(
            status_code=500,
            detail="分块数量与向量数量不一致，已中止重建（未写入任何东西）",
        )
    from .dedupe import (
        detect_near_duplicates,
        existing_chunk_hashes,
        record_review_candidates,
    )  # noqa: PLC0415
    from .versioning import chunk_content_hash  # noqa: PLC0415

    raw_chunks = list(chunks)
    raw_normalized_hash = normalized_text_hash(
        "\n".join(c.page_content for c in raw_chunks)
    )
    seen_hashes = await existing_chunk_hashes(
        pg_service.relation_db,
        int(document_row.collection_id),
        exclude_document_id=document_id,
    )
    kept_chunks = []
    kept_embeddings = []
    skipped_duplicate_chunks = 0
    for chunk, embedding in zip(chunks, embeddings):
        c_hash = chunk_content_hash(chunk.page_content)
        if c_hash in seen_hashes:
            skipped_duplicate_chunks += 1
            continue
        seen_hashes.add(c_hash)
        kept_chunks.append(chunk)
        kept_embeddings.append(embedding)
    if raw_chunks and not kept_chunks:
        raise HTTPException(
            status_code=409,
            detail="重建后的分块与集合内其它文档完全重复，未写入索引",
        )
    chunks, embeddings = kept_chunks, kept_embeddings

    old_chunks = await pg_service.chunk_get_by_document_service(doc_id=document_id)
    old_ids = [chunk.id for chunk in old_chunks]

    from sqlalchemy import delete, select as sa_select  # noqa: PLC0415
    from src.models import AuthzRelation, DocumentChunk  # noqa: PLC0415
    from src.relation import chunk_acl  # noqa: PLC0415
    from src.user.permissions.authz import AuthzService  # noqa: PLC0415

    old_resource_to_chunk = {
        PermissionService.chunk_resource_id(str(document_id), int(cid)): int(cid)
        for cid in old_ids
    }
    old_relations_by_chunk: dict[int, list] = {int(cid): [] for cid in old_ids}
    if old_resource_to_chunk:
        rel_rows = (
            await pg_service.relation_db.execute(
                sa_select(AuthzRelation).where(
                    AuthzRelation.resource_type == "chunk",
                    AuthzRelation.resource_id.in_(list(old_resource_to_chunk.keys())),
                )
            )
        ).scalars().all()
        for rel in rel_rows:
            cid = old_resource_to_chunk.get(str(rel.resource_id))
            if cid is not None:
                old_relations_by_chunk[cid].append(rel)
    acl_plan = chunk_acl.plan_rechunk_acl(
        [
            {
                "id": chunk.id,
                "content": chunk.content or "",
                "inherit_acl": bool(chunk.inherit_acl),
            }
            for chunk in old_chunks
        ],
        [{"index": i, "content": chunk.page_content} for i, chunk in enumerate(chunks)],
        old_relations_by_chunk,
    )
    doc_acl_info = await perm_service._document_info(document_id)
    acl_tenant_id = (
        doc_acl_info["collection"]["tenant_id"] if doc_acl_info else None
    )
    acl_had_restrictions = any(old_relations_by_chunk.values()) or any(
        not bool(chunk.inherit_acl) for chunk in old_chunks
    )
    pending_review_created = 0

    milvus.use_database(db_name=located["database_name"])
    available_fields = _collection_fields(milvus, located["collection_name"])
    created_at = int(time())

    # ── 先写新的 ──
    new_rows = []
    created_chunks: list = []
    created_rids: list[str] = []

    async def _cleanup_new_rows():
        if not created_chunks and not created_rids:
            return
        chunk_ids = [int(c.id) for c in created_chunks]
        if chunk_ids:
            try:
                milvus.delete(
                    collection_name=located["collection_name"],
                    filter='doc_id == "%s" and chunk_id in %s'
                    % (document_id, chunk_ids),
                )
            except Exception:  # noqa: BLE001 向量侧可能本来就不可用，尽力清理
                config_logger.warning(
                    "reindex cleanup of new vectors failed for %s", document_id
                )
        try:
            if created_rids:
                await pg_service.relation_db.execute(
                    delete(AuthzRelation).where(
                        AuthzRelation.resource_type == "chunk",
                        AuthzRelation.resource_id.in_(created_rids),
                    )
                )
            if chunk_ids:
                await pg_service.relation_db.execute(
                    delete(DocumentChunk).where(
                        DocumentChunk.doc_id == document_id,
                        DocumentChunk.id.in_(chunk_ids),
                    )
                )
            await pg_service.relation_db.commit()
        except Exception:  # noqa: BLE001
            await pg_service.relation_db.rollback()
            config_logger.exception(
                "reindex cleanup of new chunks failed for %s", document_id
            )

    try:
        for index, (chunk, embedding) in enumerate(zip(chunks, embeddings)):
            plan = acl_plan["plans"][index]
            inherit = bool(plan["inherit_acl"])
            anchor = dict(plan["anchor"] or {})
            if plan["relations"] and acl_tenant_id is None:
                inherit = False
                anchor = {
                    **anchor,
                    "pending_review": True,
                    "reason": "rechunk_acl_tenant_missing",
                }
            if bool(plan.get("pending_review")) or (
                plan["relations"] and acl_tenant_id is None
            ):
                pending_review_created += 1
            chunk_meta = chunk.metadata or {}
            row = await pg_service.chunk_create_service(
                doc_id=document_id,
                content=chunk.page_content,
                inherit_acl=inherit,
                acl_anchor=anchor,
                section_path=chunk_meta.get("section_path"),
                ordinal=int(chunk_meta.get("ordinal", index)),
                page=chunk_meta.get("page"),
            )
            created_chunks.append(row)
            if plan["relations"] and acl_tenant_id is not None:
                new_rid = PermissionService.chunk_resource_id(str(document_id), row.id)
                created_rids.append(new_rid)
                copied: set[tuple[str, str, str]] = set()
                for old_rel in plan["relations"]:
                    key = (
                        old_rel.relation,
                        old_rel.subject_type,
                        str(old_rel.subject_id),
                    )
                    if key in copied:
                        continue
                    copied.add(key)
                    pg_service.relation_db.add(
                        AuthzRelation(
                            tenant_id=int(acl_tenant_id),
                            resource_type="chunk",
                            resource_id=new_rid,
                            relation=old_rel.relation,
                            subject_type=old_rel.subject_type,
                            subject_id=old_rel.subject_id,
                            condition=dict(old_rel.condition or {}),
                            expires_at=old_rel.expires_at,
                            created_by=old_rel.created_by,
                        )
                    )
                await pg_service.relation_db.commit()
            item = {
                "embedding": [float(x) for x in embedding],
                "doc_id": str(document_id),
                "chunk_id": row.id,
            }
            if "source_type" in available_fields:
                item["source_type"] = "document"
            if "embedding_model" in available_fields:
                item["embedding_model"] = inference_bindings.embedding_identity()
            if "created_at" in available_fields:
                item["created_at"] = created_at
            apply_document_vector_fields(item, document_row, available_fields)
            new_rows.append((row, item))

        milvus.insert(
            collection_name=located["collection_name"],
            data=[item for _row, item in new_rows],
        )
        milvus.flush(collection_name=located["collection_name"])
    except HTTPException:
        await _cleanup_new_rows()
        raise
    except Exception as exc:  # noqa: BLE001
        await _cleanup_new_rows()
        config_logger.error(
            "reindex write failed for %s (%s): %s",
            document_id,
            type(exc).__name__,
            exc,
            exc_info=True,
        )
        raise HTTPException(
            status_code=502,
            detail=(
                f"新向量写入失败：{type(exc).__name__}。新分块已回滚，"
                "旧分块与旧向量保持原样未动；修好依赖后重试本接口即可收敛。"
            ),
        )

    # ── 再退休旧的（此刻新向量已经可检索；就算这一步失败也只是多几份重复，不会少内容）──
    retired, vector_retired = 0, 0
    if old_ids:
        try:
            _ensure_loaded(milvus, located["collection_name"])
            milvus.delete(
                collection_name=located["collection_name"],
                filter='doc_id == "%s" and chunk_id in %s'
                % (document_id, old_ids),
            )
            milvus.flush(collection_name=located["collection_name"])
            vector_retired = len(old_ids)
        except Exception as exc:  # noqa: BLE001
            # 明确报出来：留着旧向量意味着同一篇内容会占掉好几个检索名额，
            # 但它比「悄悄说成功」好得多，重试即可清掉。
            config_logger.error(
                "reindex could not retire old vectors for %s: %s",
                document_id,
                exc,
                exc_info=True,
            )
        else:
            for chunk_id in old_ids:
                await pg_service.chunk_delete_row_service(
                    doc_id=document_id, chunk_id=chunk_id
                )
            retired = len(old_ids)
            old_rids = list(old_resource_to_chunk.keys())
            if old_rids:
                await pg_service.relation_db.execute(
                    delete(AuthzRelation).where(
                        AuthzRelation.resource_type == "chunk",
                        AuthzRelation.resource_id.in_(old_rids),
                    )
                )
                await pg_service.relation_db.commit()
            if acl_tenant_id is not None and acl_had_restrictions:
                await AuthzService(pg_service.relation_db).bump_acl_epoch(
                    int(acl_tenant_id)
                )

    await pg_service.document_update_meta_service(
        document_id=document_id,
        meta={
            "index_status": "indexed",
            "chunk_count": len(new_rows),
            "sha256": digest,
            "size_bytes": len(contents),
            "stored_path": relative_stored,
            "embedding_model": inference_bindings.embedding_identity(),
            "reindexed_at": created_at,
        },
    )
    await pg_service.document_update_metadata_service(
        document_id,
        {"normalized_hash": raw_normalized_hash},
    )
    try:
        near = await detect_near_duplicates(
            pg_service.relation_db,
            int(document_row.collection_id),
            raw_chunks,
            exclude_document_id=document_id,
            threshold=0.82,
        )
        await record_review_candidates(
            pg_service.relation_db,
            collection_id=int(document_row.collection_id),
            document_id=document_id,
            tenant_id=acl_tenant_id,
            user_id=getattr(current_user, "id", None),
            candidates=near,
            new_title=document_row.title or "",
        )
    except Exception:  # noqa: BLE001 候选生成失败不回滚已成功的重建
        config_logger.warning("reindex review candidate detection failed for %s", document_id)

    return {
        "document_id": str(document_id),
        "chunk_count": len(new_rows),
        "retired_chunks": retired,
        "retired_vectors": vector_retired,
        "embedding_model": inference_bindings.embedding_identity(),
        # 原文换了内容就明说：这让调用方能区分「只是换了切分参数」与「顺手把新版本收进来了」
        "content_changed": old_digest is not None and old_digest != digest,
        "acl_migrated_chunks": len(acl_plan["migrated_old_ids"]),
        "acl_unmapped_chunks": len(acl_plan["unmapped_old_ids"]),
        "acl_pending_review_chunks": pending_review_created,
        "skipped_duplicate_chunks": skipped_duplicate_chunks,
    }


class DocumentMetadataIn(BaseModel):
    doc_group_id: str | None = None
    version_label: str | None = None
    status: Literal["draft", "active", "superseded", "archived"] | None = None
    valid_from: datetime | str | None = None
    valid_to: datetime | str | None = None
    source_url: str | None = None
    language: str | None = None
    domain: str | None = None
    tags: list[str] | None = None


async def _version_payload(pg_service, perm_service, user_id, document):
    pending = await pg_service.pending_review_count_by_document([document.id])
    return await _document_payload(
        document, user_id, perm_service, pending=pending.get(str(document.id), 0)
    )


@route_document.patch("/{document_id}/metadata", summary="更新文档元数据与版本字段")
async def update_document_metadata(
    document_id: UUID,
    body: DocumentMetadataIn,
    current_user=Depends(get_current_user),
    perm_service: PermissionService = Depends(get_permission_service),
    pg_service: DocumentService = Depends(get_document_service),
):
    await perm_service.require_write_document(current_user.id, str(document_id))
    fields = body.model_dump(exclude_unset=True)
    try:
        document = await pg_service.document_update_metadata_service(document_id, fields)
        if fields.get("status") == "active":
            # 状态改为 active 必须走版本激活，不能只改一个字段导致同组出现两个 active
            document = await pg_service.activate_document_version(
                document_id, actor=current_user.name
            )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return await _version_payload(pg_service, perm_service, current_user.id, document)


@route_document.post("/{document_id}/activate", summary="激活文档版本并替代同组 active 版本")
async def activate_document_version(
    document_id: UUID,
    current_user=Depends(get_current_user),
    perm_service: PermissionService = Depends(get_permission_service),
    pg_service: DocumentService = Depends(get_document_service),
):
    await perm_service.require_write_document(current_user.id, str(document_id))
    document = await pg_service.activate_document_version(
        document_id, actor=current_user.name
    )
    info = await perm_service._document_info(document_id)
    tenant_id = info["collection"]["tenant_id"] if info else None
    if tenant_id is not None:
        pg_service.relation_db.add(
            PluginAudit(
                tenant_id=tenant_id,
                user_id=current_user.id,
                profile="kb-version",
                action="activate_version",
                target=str(document_id)[:255],
                status="ok",
                detail={"doc_group_id": document.doc_group_id},
            )
        )
        await pg_service.relation_db.commit()
    return await _version_payload(pg_service, perm_service, current_user.id, document)


@route_document.get("/{document_id}/versions", summary="查看同逻辑文档的版本列表")
async def list_document_versions(
    document_id: UUID,
    current_user=Depends(get_current_user),
    perm_service: PermissionService = Depends(get_permission_service),
    pg_service: DocumentService = Depends(get_document_service),
):
    if not await perm_service.can_access_document(current_user.id, document_id):
        raise HTTPException(status_code=403, detail="您无权访问该文档所属知识库")
    doc = await pg_service.document_get_service(document_id=str(document_id))
    if doc is None:
        raise HTTPException(status_code=404, detail="Document not found")
    group_key = doc.doc_group_id or str(doc.id)
    rows = (
        await pg_service.relation_db.execute(
            select(Document)
            .where(
                Document.collection_id == doc.collection_id,
                Document.doc_group_id == group_key,
            )
            .order_by(Document.created_at.asc())
        )
    ).scalars().all()
    visible = await perm_service.filter_documents(current_user.id, rows)
    return {
        "doc_group_id": group_key,
        "items": [_doc_readmodel(item) for item in visible],
    }


@route_document.delete("/{document_id}", summary="删除文档（PG + Milvus 同步级联）")
async def delete_document(
    document_id: UUID,
    # 知识库原来只能往里加：没有任何删除入口，传错了、传重了、
    # 或者文档里有不该被检索到的内容都清不掉。这是同类产品的基线能力。
    current_user=Depends(get_current_user),
    perm_service: PermissionService = Depends(get_permission_service),
    pg_service: DocumentService = Depends(get_document_service),
    milvus: MilvusClient = Depends(get_milvus_service),
):
    doc = await pg_service.document_locate_service(document_id=document_id)
    await perm_service.require_write_document(current_user.id, str(document_id))

    # 先删向量、后删关系行：反过来一旦 Milvus 失败，PG 已经没了，
    # 那批向量就变成谁也查不到的孤儿。这个顺序下 Milvus 失败时 PG 保持完整，可重试。
    milvus.use_database(db_name=doc["database_name"])
    try:
        _ensure_loaded(milvus, doc["collection_name"])
        milvus.delete(
            collection_name=doc["collection_name"],
            filter='doc_id == "%s"' % doc["document_id"],
        )
        milvus.flush(collection_name=doc["collection_name"])
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=502,
            detail="向量删除失败（%s）：%s" % (
                type(exc).__name__,
                _vector_delete_advice(exc, "文档未删除"),
            ),
        )

    # stored_path 现在可能是相对 DOC_ADDR 的，服务层拿到手必须已经是可 open 的路径；
    # 解析不到就传 None，让 removed_file 如实回 false —— 这个字段以前一直是 false，
    # 而从来没有人看过它，于是「原文其实早就没了」这件事一直没人知道（见交接文档 §5.0）。
    resolved = _resolve_stored_path(doc.get("stored_path"))
    outcome = await pg_service.document_delete_service(
        document_id=document_id, stored_path=str(resolved) if resolved else None
    )
    return {
        **outcome,
        # 让调用方能区分「删掉了原文」与「只有记录、原文早就不在」。
        "source_was_present": resolved is not None,
    }


# ═══════════════════════════════════════════
# 分块级管理（停用 / 改正文 / 删单块）
# ═══════════════════════════════════════════

_CHUNK_FILTER = 'doc_id == "%s" and chunk_id == %d'


async def _require_chunk_write(doc_id: UUID, chunk_id: int, current_user, perm_service, pg_service):
    """所有分块写路由的第一件事：确认这一块确实属于那篇文档，并且用户能写它所在的库。

    分块主键是全局自增 id，只看 chunk_id 就能拿 A 文档的接口改到 B 文档的分块，
    跨集合、跨租户都命中得了。
    """
    owner = await pg_service.chunk_ownership_service(doc_id=doc_id, chunk_id=chunk_id)
    await perm_service.require_write_chunk(current_user.id, doc_id, chunk_id)
    return owner


def _vector_item(embedding, doc_id: UUID, chunk_id: int, available_fields: set[str]) -> dict:
    item = {
        "embedding": [float(x) for x in embedding],
        "doc_id": str(doc_id),
        "chunk_id": chunk_id,
    }
    # 这几个字段是可选的：老集合没有它们，硬塞会报 schema 不匹配。
    if "source_type" in available_fields:
        item["source_type"] = "document"
    if "embedding_model" in available_fields:
        item["embedding_model"] = inference_bindings.embedding_identity()
    if "created_at" in available_fields:
        item["created_at"] = int(time())
    return item


@route_document.patch("/chunk/{doc_id}/{chunk_id}/enabled", summary="停用/启用单个分块")
async def set_chunk_enabled(
    doc_id: UUID,
    chunk_id: int,
    enabled: bool = Body(..., embed=True),
    current_user=Depends(get_current_user),
    perm_service: PermissionService = Depends(get_permission_service),
    pg_service: DocumentService = Depends(get_document_service),
):
    """停用 = 不参与检索，但正文与向量都留着，随时可以再打开。

    专业 RAG 产品都有这一层：召回到一段过期或有问题的文字时，
    正确的动作是先把它从检索里摘出来，而不是删掉整篇文档、或者重新上传一版。
    排除在读取正文处生效（见 chunk_get_many_service），所以向量侧不用改。
    """
    await _require_chunk_write(doc_id, chunk_id, current_user, perm_service, pg_service)
    return await pg_service.chunk_set_enabled_service(
        doc_id=doc_id, chunk_id=chunk_id, enabled=enabled
    )


@route_document.patch("/{document_id}/enabled", summary="停用/启用整篇文档的分块")
async def set_document_enabled(
    document_id: UUID,
    enabled: bool = Body(..., embed=True),
    current_user=Depends(get_current_user),
    perm_service: PermissionService = Depends(get_permission_service),
    pg_service: DocumentService = Depends(get_document_service),
):
    doc = await pg_service.document_locate_service(document_id=document_id)
    await perm_service.require_write_document(current_user.id, str(document_id))
    return await pg_service.document_set_enabled_service(
        doc_id=document_id, enabled=enabled
    )


@route_document.put("/chunk/{doc_id}/{chunk_id}", summary="修改分块正文并重新向量化")
async def update_chunk(
    doc_id: UUID,
    chunk_id: int,
    content: str = Body(..., embed=True),
    # 依赖顺序：鉴权与权限排在会打 Milvus / Xinference 的依赖之前。
    # get_embedding_model 只是构造句柄，联网是在正文里 embed 的那一刻，
    # 所以模型没起来时这里仍然返回 403/404，而不是把权限判断顶成 500。
    current_user=Depends(get_current_user),
    perm_service: PermissionService = Depends(get_permission_service),
    pg_service: DocumentService = Depends(get_document_service),
    milvus: MilvusClient = Depends(get_milvus_service),
    embeddings=Depends(get_embedding_model),
):
    """分块是可以改的：切分不理想时，改这一块的正文比重传整份文档代价小得多。

    关键约束是「向量必须跟着正文走」。只更新 PG 的话，检索仍然按旧向量召回，
    而引用与上下文取的是新正文 —— 分数与内容从此对不上，而且没有任何地方会报错。
    所以顺序是：先算新向量，再换掉 Milvus 里的那条，最后才落 PG。
    """
    owner = await _require_chunk_write(doc_id, chunk_id, current_user, perm_service, pg_service)
    inference_usage.enter(user_id=current_user.id)
    new_text = content.strip()
    if not new_text:
        raise HTTPException(status_code=422, detail="分块正文不能为空")
    if new_text == (owner["content"] or "").strip():
        return {"chunk_id": chunk_id, "changed": False, "enabled": owner["enabled"]}

    try:
        embedding = (await anyio.to_thread.run_sync(
            embeddings.embed_documents, [new_text]))[0]
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=502,
            detail="向量化失败，分块未修改（模型侧：%s）" % type(exc).__name__,
        )

    collection_name = owner["collection_name"]
    milvus.use_database(db_name=owner["database_name"])
    try:
        _ensure_loaded(milvus, collection_name)
        milvus.delete(
            collection_name=collection_name,
            filter=_CHUNK_FILTER % (doc_id, chunk_id),
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=502,
            detail="旧向量删除失败（%s）：%s" % (
                type(exc).__name__,
                _vector_delete_advice(exc, "分块正文未修改"),
            ),
        )
    try:
        available = _collection_fields(milvus, collection_name)
        item = _vector_item(embedding, doc_id, chunk_id, available)
        document_row = await pg_service.document_get_service(str(doc_id))
        if document_row is not None:
            apply_document_vector_fields(item, document_row, available)
        milvus.insert(collection_name=collection_name, data=[item])
        milvus.flush(collection_name=collection_name)
    except Exception as exc:  # noqa: BLE001
        # 说清楚后果：这一条此刻检索不到，但重试本次修改就能恢复。
        raise HTTPException(
            status_code=502,
            detail="新向量写入失败：旧向量已删，该分块暂时检索不到。正文未修改，重试本次修改即可恢复（%s）"
            % type(exc).__name__,
        )

    await pg_service.chunk_touch_service(
        doc_id=doc_id, chunk_id=chunk_id, content=new_text
    )
    return {"chunk_id": chunk_id, "changed": True, "enabled": owner["enabled"]}


@route_document.delete("/chunk/{doc_id}/{chunk_id}", summary="删除单个分块（PG + Milvus）")
async def delete_chunk(
    doc_id: UUID,
    chunk_id: int,
    current_user=Depends(get_current_user),
    perm_service: PermissionService = Depends(get_permission_service),
    pg_service: DocumentService = Depends(get_document_service),
    milvus: MilvusClient = Depends(get_milvus_service),
):
    """删一块而不必删整篇文档。

    顺序沿用文档删除那条：先向量后 PG。反过来一旦 Milvus 失败，PG 行已经没了，
    那条向量就成了谁也查不到、也删不掉的孤儿。
    """
    owner = await _require_chunk_write(doc_id, chunk_id, current_user, perm_service, pg_service)
    collection_name = owner["collection_name"]
    milvus.use_database(db_name=owner["database_name"])
    try:
        _ensure_loaded(milvus, collection_name)
        milvus.delete(
            collection_name=collection_name,
            filter=_CHUNK_FILTER % (doc_id, chunk_id),
        )
        milvus.flush(collection_name=collection_name)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=502,
            detail="向量删除失败（%s）：%s" % (
                type(exc).__name__,
                _vector_delete_advice(exc, "分块未删除"),
            ),
        )
    await pg_service.chunk_delete_row_service(doc_id=doc_id, chunk_id=chunk_id)
    return {"message": "分块 %d 已删除" % chunk_id, "chunk_id": chunk_id}


@route_document.post("/recall", summary="检索预览（统一检索路径，不调用大模型）")
async def recall_test(
    collection_name: str = Body(..., embed=True),
    database_name: str = Body(..., embed=True),
    query: str = Body(..., embed=True),
    top_k: int = Body(10, embed=True),
    rerank: bool = Body(True, embed=True),
    status: str | None = Body(None, embed=True),
    domain: str | None = Body(None, embed=True),
    language: str | None = Body(None, embed=True),
    as_of: datetime | str | None = Body(None, embed=True),
    deep: bool = Body(False, embed=True),
    current_user=Depends(get_current_user),
    perm_service: PermissionService = Depends(get_permission_service),
    document_service: DocumentService = Depends(get_document_service),
    vector_document_service: VectorDocumentService = Depends(
        get_vector_document_service
    ),
    llm_service: LLMService = Depends(get_llm_service),
):
    """命中测试：给一句话，看知识库到底召回了什么、分数多少。

    这是 RAGFlow / Dify 这类产品里排障价值最高的一个子功能 ——
    「回答不对」分成三种：没召回到、召回到但排序靠后、召回到也排第一但模型没用好。
    没有这个面板就只能靠改 .env 重启再猜。
    刻意不调用大模型：既快又省，也不会把预览算进用量配额。
    """
    await perm_service.require_read_source(
        current_user.id, database_name, collection_name
    )
    page = max(1, int(top_k or 10))
    if document_service is None or not hasattr(llm_service, "rerank_items"):
        # 兼容旧测试桩/旧注入形状；生产依赖始终是统一 RetrievalService。
        from src.vector.documents.acl import build_source_filters  # noqa: PLC0415

        fetch_limit = min(max(page * 3, page), 80)
        filters = await build_source_filters(
            perm_service, current_user.id, [(database_name, collection_name)]
        )
        hits = await vector_document_service.document_query_service(
            database_name=database_name,
            collection_name=collection_name,
            data=query,
            limit=fetch_limit,
            filter_expr=filters.get((database_name, collection_name)),
        )
        hits = await perm_service.filter_chunk_hits(
            current_user.id, hits, nested_entity=True
        )
        if rerank:
            ranked = await llm_service.rerank(
                question=query, context=hits, collection_name=collection_name
            )
            mode = "rerank"
        else:
            ranked = await llm_service.hydrate_texts(llm_service.vector_rank(hits))
            mode = "vector"
        references = await llm_service.parse_references(ranked)
        titles = {r.get("id"): r.get("title") for r in references}
        return {
            "mode": mode,
            "candidate_count": len(hits),
            "returned": len(ranked),
            "results": [
                {
                    "doc_id": item.get("doc_id"),
                    "document_title": titles.get(item.get("doc_id")),
                    "chunk_id": item.get("chunk_id"),
                    "relevance_score": item.get("relevance_score"),
                    "text": item.get("text"),
                }
                for item in ranked
            ],
        }
    filter_status = None if status in ("all", "*") else (status or "active")
    result = await RetrievalService(
        llm_service=llm_service,
        document_service=vector_document_service,
        relation_db=document_service.relation_db,
        relation_docs=document_service,
    ).retrieve(
        query=query,
        sources=[{"database_name": database_name, "collection_name": collection_name}],
        user_id=current_user.id,
        permission_service=perm_service,
        document_filter=DocumentFilter(
            status=filter_status,
            as_of=as_of,
            domain=domain,
            language=language,
        ),
        deep=deep,
        rerank=rerank,
        limit=max(page, 10),
    )
    return {
        "mode": result.mode,
        "candidate_count": int(result.trace.get("candidates") or 0),
        "returned": len(result.citations),
        "results": result.results(limit=page),
        "trace": result.trace,
        "degraded": result.degraded,
    }


# ═══════════════════════════════════════════
# 异步入库、解析能力与重复/冲突审阅
# ═══════════════════════════════════════════


async def _prepare_upload_target(
    collection_service: CollectionService,
    collection_name: str,
    database_name: str,
):
    collection = await collection_service.collection_get_service(name=collection_name)
    if not collection:
        raise HTTPException(status_code=404, detail="Collection not found in PG")
    owner = await collection_service.collection_database_name_service(name=collection_name)
    if owner and owner != database_name:
        raise HTTPException(
            status_code=409,
            detail=f"集合「{collection_name}」属于知识库「{owner}」，不在「{database_name}」里",
        )
    return collection


def _job_scope_payload(
    *,
    database_name: str,
    collection_name: str,
    doc_group_id: str | None = None,
    version_label: str | None = None,
    valid_from: str | None = None,
    valid_to: str | None = None,
    source_url: str | None = None,
    language: str | None = None,
    domain: str | None = None,
    tags: str | None = None,
) -> dict:
    return {
        "database_name": database_name,
        "collection_name": collection_name,
        "doc_group_id": doc_group_id,
        "version_label": version_label,
        "valid_from": valid_from,
        "valid_to": valid_to,
        "source_url": source_url,
        "language": language,
        "domain": domain,
        "tags": [part.strip() for part in (tags or "").split(",") if part.strip()],
    }


async def _stage_job_file(
    file: UploadFile,
    *,
    collection_id: int,
    collection_name: str,
    database_name: str,
    current_user,
    pg_service: DocumentService,
    collection_service: CollectionService,
    scope: dict,
    batch_id: str | None = None,
) -> dict:
    from .ingest_jobs import collection_tenant_id, create_job, job_dict  # noqa: PLC0415

    safe_filename = Path(file.filename or "upload.bin").name
    extension = Path(safe_filename).suffix.lower()
    if extension not in _ALLOWED_EXTENSIONS:
        raise _extension_not_supported(extension)
    collection = await _prepare_upload_target(
        collection_service, collection_name, database_name
    )
    if collection.id != collection_id:
        raise HTTPException(status_code=409, detail="集合在排队前发生了变化，请重试")
    doc_dir = Path(doc_addr)
    doc_dir.mkdir(parents=True, exist_ok=True)
    document_id = uuid4()
    destination = doc_dir / f"{document_id}-{safe_filename}"
    try:
        digest, written = await _stage_upload_stream(file, destination)
    except _TooLarge:
        destination.unlink(missing_ok=True)
        raise HTTPException(
            status_code=413,
            detail=f"文件超过上限 {max_upload_bytes // (1024 * 1024)} MB",
        )
    except Exception:
        destination.unlink(missing_ok=True)
        raise
    try:
        tenant_id = await collection_tenant_id(pg_service.relation_db, collection_id)
        payload = {
            **scope,
            "document_id": str(document_id),
            "relative_path": destination.name,
            "sha256": digest,
            "size_bytes": written,
            "uploader": current_user.name,
            **({"batch_id": batch_id} if batch_id else {}),
        }
        job = await create_job(
            pg_service.relation_db,
            collection_id=collection_id,
            user_id=current_user.id,
            tenant_id=tenant_id,
            job_type="upload",
            payload=payload,
            filename=safe_filename,
            source_path=str(destination),
            document_id=document_id,
        )
    except Exception:
        destination.unlink(missing_ok=True)
        raise
    return job_dict(job)


@route_document.get("/parsers", summary="当前部署的解析能力矩阵")
async def list_parser_capabilities(
    current_user=Depends(get_current_user),
):
    from src.vector.documents.capabilities import parser_capabilities  # noqa: PLC0415

    return parser_capabilities()


@route_document.post("/upload-jobs", summary="提交单文件异步知识库入库任务")
async def create_upload_job(
    collection_name: str = Form(...),
    database_name: str = Form(default="default"),
    file: UploadFile = File(...),
    doc_group_id: str | None = Form(default=None),
    version_label: str | None = Form(default=None),
    valid_from: str | None = Form(default=None),
    valid_to: str | None = Form(default=None),
    source_url: str | None = Form(default=None),
    language: str | None = Form(default=None),
    domain: str | None = Form(default=None),
    tags: str | None = Form(default=None),
    current_user=Depends(get_current_user),
    perm_service: PermissionService = Depends(get_permission_service),
    pg_service: DocumentService = Depends(get_document_service),
    collection_service: CollectionService = Depends(get_collection_service),
):
    await perm_service.require_write_collection(current_user.id, collection_name)
    collection = await _prepare_upload_target(
        collection_service, collection_name, database_name
    )
    return await _stage_job_file(
        file,
        collection_id=collection.id,
        collection_name=collection_name,
        database_name=database_name,
        current_user=current_user,
        pg_service=pg_service,
        collection_service=collection_service,
        scope=_job_scope_payload(
            database_name=database_name,
            collection_name=collection_name,
            doc_group_id=doc_group_id,
            version_label=version_label,
            valid_from=valid_from,
            valid_to=valid_to,
            source_url=source_url,
            language=language,
            domain=domain,
            tags=tags,
        ),
    )


@route_document.post("/batch-upload", summary="批量提交异步知识库入库任务")
async def create_batch_upload_jobs(
    collection_name: str = Form(...),
    database_name: str = Form(default="default"),
    files: list[UploadFile] = File(...),
    doc_group_id: str | None = Form(default=None),
    version_label: str | None = Form(default=None),
    valid_from: str | None = Form(default=None),
    valid_to: str | None = Form(default=None),
    source_url: str | None = Form(default=None),
    language: str | None = Form(default=None),
    domain: str | None = Form(default=None),
    tags: str | None = Form(default=None),
    current_user=Depends(get_current_user),
    perm_service: PermissionService = Depends(get_permission_service),
    pg_service: DocumentService = Depends(get_document_service),
    collection_service: CollectionService = Depends(get_collection_service),
):
    await perm_service.require_write_collection(current_user.id, collection_name)
    collection = await _prepare_upload_target(
        collection_service, collection_name, database_name
    )
    batch_id = uuid4().hex[:16]
    scope = _job_scope_payload(
        database_name=database_name,
        collection_name=collection_name,
        doc_group_id=doc_group_id,
        version_label=version_label,
        valid_from=valid_from,
        valid_to=valid_to,
        source_url=source_url,
        language=language,
        domain=domain,
        tags=tags,
    )
    jobs = []
    errors = []
    for file in files:
        filename = Path(file.filename or "upload.bin").name
        try:
            job = await _stage_job_file(
                file,
                collection_id=collection.id,
                collection_name=collection_name,
                database_name=database_name,
                current_user=current_user,
                pg_service=pg_service,
                collection_service=collection_service,
                scope=scope,
                batch_id=batch_id,
            )
            jobs.append(job)
        except HTTPException as exc:
            errors.append(
                {"filename": filename, "status": exc.status_code, "detail": str(exc.detail)}
            )
        except Exception as exc:  # noqa: BLE001 单个文件失败不影响其它文件
            errors.append({"filename": filename, "status": 500, "detail": type(exc).__name__})
    return {"batch_id": batch_id, "jobs": jobs, "errors": errors}


@route_document.get("/jobs", summary="知识库入库/重建任务列表")
async def list_kb_jobs(
    collection_id: int | None = None,
    status: str | None = None,
    job_type: str | None = None,
    limit: int = 100,
    current_user=Depends(get_current_user),
    pg_service: DocumentService = Depends(get_document_service),
):
    from .ingest_jobs import job_dict, list_jobs  # noqa: PLC0415

    jobs = await list_jobs(
        pg_service.relation_db,
        collection_id=collection_id,
        status=status,
        job_type=job_type,
        user_id=None if is_admin(current_user) else current_user.id,
        limit=limit,
    )
    return [job_dict(job) for job in jobs]


async def _job_or_404(pg_service: DocumentService, job_id: str) -> KbIngestJob:
    job = await pg_service.relation_db.get(KbIngestJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    return job


async def _require_job_access(job: KbIngestJob, current_user, perm_service):
    if is_admin(current_user):
        return
    if job.user_id == current_user.id:
        return
    if job.collection_id in await perm_service.accessible_collection_ids(current_user.id):
        return
    raise HTTPException(status_code=403, detail="无权查看该任务")


@route_document.get("/jobs/{job_id}", summary="知识库任务详情")
async def get_kb_job(
    job_id: str,
    current_user=Depends(get_current_user),
    perm_service: PermissionService = Depends(get_permission_service),
    pg_service: DocumentService = Depends(get_document_service),
):
    from .ingest_jobs import job_dict  # noqa: PLC0415

    job = await _job_or_404(pg_service, job_id)
    await _require_job_access(job, current_user, perm_service)
    return job_dict(job)


@route_document.post("/jobs/{job_id}/cancel", summary="取消待执行的知识库任务")
async def cancel_kb_job(
    job_id: str,
    current_user=Depends(get_current_user),
    perm_service: PermissionService = Depends(get_permission_service),
    pg_service: DocumentService = Depends(get_document_service),
):
    from .ingest_jobs import cancel_job, job_dict  # noqa: PLC0415

    job = await _job_or_404(pg_service, job_id)
    await _require_job_access(job, current_user, perm_service)
    return job_dict(await cancel_job(pg_service.relation_db, job))


@route_document.post("/jobs/{job_id}/retry", summary="重试失败/取消的知识库任务")
async def retry_kb_job(
    job_id: str,
    current_user=Depends(get_current_user),
    perm_service: PermissionService = Depends(get_permission_service),
    pg_service: DocumentService = Depends(get_document_service),
):
    from .ingest_jobs import job_dict, retry_job  # noqa: PLC0415

    job = await _job_or_404(pg_service, job_id)
    await _require_job_access(job, current_user, perm_service)
    return job_dict(await retry_job(pg_service.relation_db, job))


@route_document.post("/{document_id}/reindex-jobs", summary="提交异步重建索引任务")
async def create_reindex_job(
    document_id: UUID,
    current_user=Depends(get_current_user),
    perm_service: PermissionService = Depends(get_permission_service),
    pg_service: DocumentService = Depends(get_document_service),
):
    from .ingest_jobs import collection_tenant_id, create_job, job_dict  # noqa: PLC0415

    located = await pg_service.document_locate_service(document_id=document_id)
    await perm_service.require_write_document(current_user.id, str(document_id))
    if _resolve_stored_path(located.get("stored_path")) is None:
        raise HTTPException(status_code=409, detail="原文已不在磁盘上，无法重建")
    collection_id = (
        await pg_service.relation_db.execute(
            select(Document.collection_id).where(Document.id == document_id)
        )
    ).scalar_one()
    tenant_id = await collection_tenant_id(pg_service.relation_db, collection_id)
    job = await create_job(
        pg_service.relation_db,
        collection_id=collection_id,
        user_id=current_user.id,
        tenant_id=tenant_id,
        job_type="reindex",
        payload={
            "database_name": located["database_name"],
            "collection_name": located["collection_name"],
        },
        filename=located["title"],
        document_id=document_id,
    )
    return job_dict(job)


class ReviewResolveIn(BaseModel):
    action: Literal["ignore", "merge", "supersede"]
    note: str | None = None


def _review_dict(row: KbReviewCandidate, doc_title=None, matched_title=None, collection_name=None) -> dict:
    return {
        "id": row.id,
        "collection_id": row.collection_id,
        "collection_name": collection_name,
        "document_id": str(row.document_id),
        "document_title": doc_title,
        "matched_document_id": str(row.matched_document_id) if row.matched_document_id else None,
        "matched_document_title": matched_title,
        "matched_chunk_id": row.matched_chunk_id,
        "kind": row.kind,
        "score": row.score,
        "status": row.status,
        "detail": row.detail or {},
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


@route_document.get("/reviews", summary="重复/版本冲突待审阅列表")
async def list_kb_reviews(
    collection_id: int | None = None,
    status: str = "pending",
    kind: str | None = None,
    limit: int = 100,
    current_user=Depends(get_current_user),
    perm_service: PermissionService = Depends(get_permission_service),
    pg_service: DocumentService = Depends(get_document_service),
):
    from src.models import Collection as CollectionModel  # noqa: PLC0415

    doc_alias = aliased(Document)
    matched_alias = aliased(Document)
    stmt = (
        select(KbReviewCandidate, doc_alias.title, matched_alias.title, CollectionModel.name)
        .outerjoin(doc_alias, doc_alias.id == KbReviewCandidate.document_id)
        .outerjoin(matched_alias, matched_alias.id == KbReviewCandidate.matched_document_id)
        .outerjoin(CollectionModel, CollectionModel.id == KbReviewCandidate.collection_id)
        .order_by(KbReviewCandidate.created_at.desc())
        .limit(max(1, min(limit, 200)))
    )
    if collection_id is not None:
        stmt = stmt.where(KbReviewCandidate.collection_id == collection_id)
    if status and status != "all":
        stmt = stmt.where(KbReviewCandidate.status == status)
    if kind:
        stmt = stmt.where(KbReviewCandidate.kind == kind)
    if not is_admin(current_user):
        accessible = await perm_service.accessible_collection_ids(current_user.id)
        if not accessible:
            return []
        stmt = stmt.where(KbReviewCandidate.collection_id.in_(accessible))
    rows = (await pg_service.relation_db.execute(stmt)).all()
    return [
        _review_dict(row, doc_title, matched_title, collection_name)
        for row, doc_title, matched_title, collection_name in rows
    ]


@route_document.post("/reviews/{review_id}/resolve", summary="处理重复/冲突审阅候选")
async def resolve_kb_review(
    review_id: str,
    body: ReviewResolveIn,
    current_user=Depends(get_current_user),
    perm_service: PermissionService = Depends(get_permission_service),
    pg_service: DocumentService = Depends(get_document_service),
):
    db = pg_service.relation_db
    row = await db.get(KbReviewCandidate, review_id)
    if row is None:
        raise HTTPException(status_code=404, detail="审阅候选不存在")
    if not is_admin(current_user):
        accessible = await perm_service.accessible_collection_ids(current_user.id)
        if row.collection_id not in accessible:
            raise HTTPException(status_code=403, detail="无权处理该审阅候选")
    await perm_service.require_write_document(current_user.id, str(row.document_id))
    target_status = {"ignore": "ignored", "merge": "merged", "supersede": "superseded"}[body.action]
    if row.status == target_status:
        doc = await db.get(Document, row.document_id)
        matched = await db.get(Document, row.matched_document_id) if row.matched_document_id else None
        return _review_dict(row, doc.title if doc else None, matched.title if matched else None)
    if row.status != "pending":
        raise HTTPException(status_code=409, detail=f"审阅候选已处理为 {row.status}")

    doc = await db.get(Document, row.document_id)
    matched = (
        await db.get(Document, row.matched_document_id)
        if row.matched_document_id
        else None
    )
    if doc is None:
        raise HTTPException(status_code=404, detail="文档不存在")
    now = datetime.now(timezone.utc)
    if body.action == "merge":
        if matched is None:
            raise HTTPException(status_code=409, detail="合并候选缺少匹配文档")
        doc.status = "archived"
        doc.superseded_by = str(matched.id)
        doc.meta = {
            **(doc.meta or {}),
            "merged_into": str(matched.id),
            "merged_at": now.isoformat(),
            "merge_note": body.note,
        }
        if doc.valid_to is None or (doc.valid_to and doc.valid_to > now):
            doc.valid_to = now
    elif body.action == "supersede":
        if matched is None:
            raise HTTPException(status_code=409, detail="替代候选缺少被替代文档")
        group = matched.doc_group_id or str(matched.id)
        matched.doc_group_id = group
        doc.doc_group_id = group
        doc.supersedes_id = str(matched.id)
        matched.status = "superseded"
        matched.superseded_by = str(doc.id)
        if matched.valid_to is None or matched.valid_to > now:
            matched.valid_to = now
        doc.status = "active"
        doc.superseded_by = None
        if doc.valid_to is not None and doc.valid_to <= now:
            doc.valid_to = None
    row.status = target_status
    row.detail = {
        **(row.detail or {}),
        "resolution": body.action,
        "note": body.note,
        "resolved_by": current_user.name,
    }
    info = await perm_service._document_info(row.document_id)
    tenant_id = info["collection"]["tenant_id"] if info else row.tenant_id
    db.add(
        PluginAudit(
            tenant_id=tenant_id,
            user_id=current_user.id,
            profile="kb-review",
            action=f"resolve_{body.action}",
            target=str(row.id)[:255],
            status="ok",
            detail={
                "document_id": str(row.document_id),
                "matched_document_id": str(row.matched_document_id) if row.matched_document_id else None,
                "note": body.note,
            },
        )
    )
    await db.commit()
    await db.refresh(row)
    return _review_dict(row, doc.title, matched.title if matched else None)


@route_document.post("/backfill-hashes", summary="回填旧文档/分块的去重哈希（管理员）")
async def backfill_kb_hashes(
    current_user=Depends(get_current_user),
    pg_service: DocumentService = Depends(get_document_service),
):
    if not is_admin(current_user):
        raise HTTPException(status_code=403, detail="仅管理员可执行回填")
    from .dedupe import backfill_document_hashes  # noqa: PLC0415

    return await backfill_document_hashes(pg_service.relation_db)
