from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

from fastapi import Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import delete, func, or_, tuple_, update
from sqlalchemy.future import select
from src.client import get_relation_db
from src.models import Collection, Database, Document, DocumentChunk, KbReviewCandidate, PluginAudit
from .versioning import (
    DocumentFilter,
    active_document_clause,
    chunk_content_hash,
    document_filter_clause,
    ensure_aware,
    normalize_status,
    version_snapshot,
)


class DocumentService:
    def __init__(self, relation_db: AsyncSession):
        self.relation_db = relation_db

    async def document_create_service(
        self,
        id: UUID,
        title: str,
        uploader: str,
        collection_id: int,
        meta: dict,
        *,
        doc_group_id: str | None = None,
        version_label: str | None = None,
        status: str = "active",
        valid_from: datetime | str | None = None,
        valid_to: datetime | str | None = None,
        source_url: str | None = None,
        language: str | None = None,
        domain: str | None = None,
        tags: list[str] | None = None,
        normalized_hash: str | None = None,
        supersedes_id: str | None = None,
    ):
        existing = await self.relation_db.execute(select(Document).where(Document.id == id))
        if existing.scalar_one_or_none():
            raise HTTPException(status_code=400, detail="Document already exists")
        document = Document(
            id=id,
            title=title,
            uploader=uploader,
            collection_id=collection_id,
            meta=meta,
            doc_group_id=(str(doc_group_id).strip() if doc_group_id else str(id)),
            version_label=(version_label or "").strip() or None,
            status=normalize_status(status),
            valid_from=ensure_aware(valid_from),
            valid_to=ensure_aware(valid_to),
            source_url=(source_url or "").strip() or None,
            language=(language or "").strip() or None,
            domain=(domain or "").strip() or None,
            tags=[str(tag).strip() for tag in (tags or []) if str(tag).strip()][:50],
            normalized_hash=normalized_hash,
            supersedes_id=(str(supersedes_id).strip() if supersedes_id else None),
        )
        self.relation_db.add(document)
        await self.relation_db.commit()
        await self.relation_db.refresh(document)
        return document

    async def document_update_metadata_service(
        self, document_id: UUID, fields: dict, *, actor: str = "user"
    ) -> Document:
        result = await self.relation_db.execute(
            select(Document).where(Document.id == document_id)
        )
        document = result.scalar_one_or_none()
        if not document:
            raise HTTPException(status_code=404, detail="Document not found")
        editable = {
            "doc_group_id",
            "version_label",
            "status",
            "valid_from",
            "valid_to",
            "source_url",
            "language",
            "domain",
            "tags",
            "normalized_hash",
        }
        requested_active = normalize_status(fields.get("status")) == "active" if "status" in fields else False
        for key, value in fields.items():
            if key not in editable:
                continue
            if key in ("valid_from", "valid_to"):
                setattr(document, key, ensure_aware(value))
            elif key == "status":
                # active 是生命周期动作，延迟到版本激活里统一处理，避免同组瞬时/永久双 active
                if requested_active:
                    continue
                document.status = normalize_status(value)
            elif key == "tags":
                document.tags = [
                    str(tag).strip() for tag in (value or []) if str(tag).strip()
                ][:50]
            elif key == "normalized_hash":
                document.normalized_hash = (
                    str(value).strip()[:64] if value is not None and str(value).strip() else None
                )
            elif key == "doc_group_id":
                document.doc_group_id = (
                    str(value).strip() if value is not None and str(value).strip() else None
                )
            elif key in ("version_label", "source_url", "language", "domain"):
                cleaned = str(value).strip() if value is not None else ""
                limit = 1024 if key == "source_url" else 64 if key in ("version_label", "domain") else 16
                setattr(document, key, cleaned[:limit] or None)
        if requested_active:
            await self.relation_db.flush()
            return await self.activate_document_version(document_id, actor=actor)
        await self.relation_db.commit()
        await self.relation_db.refresh(document)
        return document

    async def activate_document_version(
        self, document_id: UUID, *, actor: str = "user"
    ) -> Document:
        """把目标版本设为 active；同集合同 doc_group 的其他 active 版本标 superseded。"""
        result = await self.relation_db.execute(
            select(Document).where(Document.id == document_id)
        )
        target = result.scalar_one_or_none()
        if not target:
            raise HTTPException(status_code=404, detail="Document not found")
        now = datetime.now(timezone.utc)
        group_key = target.doc_group_id or str(target.id)
        if not target.doc_group_id:
            target.doc_group_id = group_key
        siblings = (
            await self.relation_db.execute(
                select(Document).where(
                    Document.collection_id == target.collection_id,
                    Document.doc_group_id == group_key,
                    Document.id != target.id,
                    Document.status == "active",
                )
            )
        ).scalars().all()
        previous_id = None
        for sibling in siblings:
            sibling.status = "superseded"
            sibling.superseded_by = str(target.id)
            if sibling.valid_to is None or ensure_aware(sibling.valid_to) > now:
                sibling.valid_to = now
            previous_id = str(sibling.id)
        if previous_id and not target.supersedes_id:
            target.supersedes_id = previous_id
        # 先让旧 active 让位并落库，再写目标 active：兼容数据库的
        # 「同组唯一 active」partial unique index（同一事务内仍可回滚）。
        await self.relation_db.flush()
        target.status = "active"
        target.superseded_by = None
        # 回滚/激活旧版本时清除之前 supersede 写入的到期时间，避免重新激活仍被有效期过滤掉。
        if ensure_aware(target.valid_to) is not None and ensure_aware(target.valid_to) <= now:
            target.valid_to = None
        tenant_id = (
            await self.relation_db.execute(
                select(Database.tenant_id)
                .join(Collection, Collection.database_id == Database.id)
                .where(Collection.id == target.collection_id)
            )
        ).scalar_one_or_none()
        self.relation_db.add(
            PluginAudit(
                tenant_id=tenant_id,
                profile="kb-version",
                action="activate_version",
                target=str(target.id)[:255],
                status="ok",
                detail={"doc_group_id": group_key, "previous_active": previous_id, "actor": actor},
            )
        )
        await self.relation_db.commit()
        await self.relation_db.refresh(target)
        return target

    async def chunk_get_many_service(
        self,
        pairs,
        include_disabled: bool = False,
        active_only: bool = True,
        document_filter: DocumentFilter | None = None,
    ):
        """一次取回多组 (doc_id, chunk_id) 的分块正文。

        重排原来对每个向量命中各查一次库、再各发一次模型调用，
        而每次只喂一个候选 —— 给单个文档排序没有意义，
        还把 N 次网络往返串在回答路径上。这里收成一次查询 + 一次批量打分。

        include_disabled=False 是「停用分块不参与检索」的唯一执行点：
        向量检索只返回 (doc_id, chunk_id)，正文一律从这里取，
        所以查不到行就等于这条命中不存在 —— 不必给 Milvus 集合加标量字段，
        也就不必重建已有集合。管理界面自己读分块时传 True。
        """
        unique = list({(str(d), c) for d, c in pairs if d is not None})
        if not unique:
            return []
        query = select(DocumentChunk).where(
            tuple_(DocumentChunk.doc_id, DocumentChunk.id).in_(unique)
        )
        if active_only or document_filter is not None:
            query = query.join(Document, Document.id == DocumentChunk.doc_id).where(
                document_filter_clause(document_filter)
                if document_filter is not None
                else active_document_clause()
            )
        if not include_disabled:
            query = query.where(DocumentChunk.enabled.is_(True))
        result = await self.relation_db.execute(query)
        return result.scalars().all()

    async def document_find_by_digest(self, collection_id: int, sha256: str):
        """同一集合里内容完全相同的文档标题，没有则 None。

        sha256 从第一天起就写进 meta，但从来没被查过 —— 于是重复上传同一个文件
        会在 Milvus 里堆出两份一样的向量，检索时同一页内容连占好几个名额。
        """
        result = await self.relation_db.execute(
            select(Document.title)
            .where(
                Document.collection_id == collection_id,
                Document.meta["sha256"].astext == sha256,
            )
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def document_find_by_normalized_hash(
        self, collection_id: int, normalized_hash: str, *, exclude_id=None
    ) -> Document | None:
        if not normalized_hash:
            return None
        query = select(Document).where(
            Document.collection_id == collection_id,
            Document.normalized_hash == normalized_hash,
        )
        if exclude_id is not None:
            query = query.where(Document.id != exclude_id)
        return (await self.relation_db.execute(query.limit(1))).scalar_one_or_none()

    async def document_locate_service(self, document_id: UUID):
        """一次拿齐删除所需的归属信息：文档 -> 集合 -> 数据库 + 落盘路径。

        原来要拿这些得三次查询，而删除路径上多一次查询就多一个失败点。
        """
        result = await self.relation_db.execute(
            select(
                Document.id,
                Document.title,
                Document.meta,
                Collection.name,
                Database.name,
            )
            .join(Collection, Collection.id == Document.collection_id)
            .join(Database, Database.id == Collection.database_id)
            .where(Document.id == document_id)
        )
        row = result.first()
        if not row:
            raise HTTPException(status_code=404, detail="文档不存在")
        doc_id, title, meta, collection_name, database_name = row
        return {
            "document_id": str(doc_id),
            "title": title,
            "collection_name": collection_name,
            "database_name": database_name,
            "stored_path": (meta or {}).get("stored_path"),
        }

    async def collection_locate_service(self, collection_id: int):
        """集合 -> (集合名, 所属库名)，一次查询。权限判断与向量写入都要用这两个名字。"""
        result = await self.relation_db.execute(
            select(Collection.name, Database.name)
            .join(Database, Database.id == Collection.database_id)
            .where(Collection.id == collection_id)
        )
        row = result.first()
        if not row:
            raise HTTPException(status_code=404, detail="集合不存在")
        return {"collection_name": row[0], "database_name": row[1]}

    async def document_delete_service(self, document_id: UUID, stored_path=None):
        """删 PG 文档（分块由 ORM 级联带走）、清资源 ACL 并清掉落盘文件。"""
        result = await self.relation_db.execute(
            select(Document).where(Document.id == document_id)
        )
        doc = result.scalar_one_or_none()
        if not doc:
            raise HTTPException(status_code=404, detail="文档不存在")
        doc_title = doc.title
        chunk_result = await self.relation_db.execute(
            select(DocumentChunk.id).where(DocumentChunk.doc_id == document_id)
        )
        chunk_ids = [int(row[0]) for row in chunk_result.all()]
        from src.user.permissions.authz import purge_resource_relations  # noqa: PLC0415
        from src.user.permissions.service import PermissionService  # noqa: PLC0415

        info = await PermissionService(self.relation_db)._document_info(document_id)
        tenant_id = info["collection"]["tenant_id"] if info else None
        if tenant_id is not None:
            await purge_resource_relations(
                self.relation_db,
                tenant_id=tenant_id,
                resource_type="document",
                resource_ids=[str(document_id)],
            )
            if chunk_ids:
                await purge_resource_relations(
                    self.relation_db,
                    tenant_id=tenant_id,
                    resource_type="chunk",
                    resource_ids=[
                        PermissionService.chunk_resource_id(str(document_id), cid)
                        for cid in chunk_ids
                    ],
                )
        await self.relation_db.execute(
            delete(KbReviewCandidate).where(
                or_(
                    KbReviewCandidate.document_id == document_id,
                    KbReviewCandidate.matched_document_id == document_id,
                )
            )
        )
        await self.relation_db.delete(doc)
        await self.relation_db.commit()
        removed_file = False
        if stored_path:
            path = Path(stored_path)
            if path.is_file():
                path.unlink()
                removed_file = True
        return {
            "message": f"文档 {doc_title} 已删除",
            "removed_file": removed_file,
        }

    async def document_get_all_service(self, database_ids=None):
        """database_ids 不为 None 时只返回这些库里的文档。

        /all 原来一声不响地把全租户所有文档都交出去（只带标题、上传人、meta），
        而知识库控制台对所有登录用户开放 —— 别人的语料清单就是现成的。
        传 None 是管理员路径：调用方自己决定要不要限定范围。
        """
        query = select(Document)
        if database_ids is not None:
            query = query.join(Collection, Collection.id == Document.collection_id).where(
                Collection.database_id.in_(database_ids)
            )
        result = await self.relation_db.execute(query)
        return result.scalars().all()

    async def document_get_all_by_collections_service(self, collection_ids):
        ids = list(collection_ids or [])
        if not ids:
            return []
        result = await self.relation_db.execute(
            select(Document).where(Document.collection_id.in_(ids))
        )
        return result.scalars().all()

    async def document_get_by_collection_service(self, collection_id: int, database_ids=None):
        query = select(Document).where(Document.collection_id == collection_id)
        if database_ids is not None:
            query = query.join(Collection, Collection.id == Document.collection_id).where(
                Collection.database_id.in_(database_ids)
            )
        result = await self.relation_db.execute(query)
        return result.scalars().all()

    async def document_get_service(self, document_id: str):
        result = await self.relation_db.execute(
            select(Document).where(Document.id == document_id)
        )
        return result.scalar_one_or_none()

    async def embedding_models_for_databases(
        self, database_names: list[str]
    ) -> dict[str, list[str]]:
        """这些库实际用过哪些 embedding 模型（从文档 meta 里取，不新增任何列）。

        跨库检索的前置判断：L2 距离只在**同一个模型**产生的向量之间有可比意义。
        模型不一致时两路结果混排出来的次序是随机的，而它看起来完全正常 ——
        这是最难发现的一类质量塌陷，所以宁可拒绝。
        """
        if not database_names:
            return {}
        result = await self.relation_db.execute(
            select(
                Database.name,
                Document.meta["embedding_model"].as_string().label("model"),
            )
            .join(Collection, Collection.database_id == Database.id)
            .join(Document, Document.collection_id == Collection.id)
            .where(Database.name.in_(database_names))
        )
        models: dict[str, set[str]] = {}
        for name, model in result.all():
            if model:
                models.setdefault(name, set()).add(model)
        return {key: sorted(values) for key, values in models.items()}

    async def document_locations(self, doc_ids: list[str]) -> dict[str, dict]:
        """这批文档归属哪个库 / 哪个集合。跨库检索的引用必须带来源，
        否则两个库里同名的文档在界面上就是一条东西。"""
        if not doc_ids:
            return {}
        result = await self.relation_db.execute(
            select(
                Document.id,
                Document.title,
                Collection.name.label("collection_name"),
                Database.name.label("database_name"),
            )
            .join(Collection, Collection.id == Document.collection_id)
            .join(Database, Database.id == Collection.database_id)
            .where(Document.id.in_([UUID(str(doc_id)) for doc_id in doc_ids]))
        )
        return {
            str(row.id): {
                "title": row.title,
                "collection_name": row.collection_name,
                "database_name": row.database_name,
            }
            for row in result.all()
        }

    async def document_describe_service(self, document_id: str):
        result = await self.relation_db.execute(
            select(Document).where(Document.id == document_id)
        )
        document = result.scalar_one_or_none()
        if document is None:
            # 唯一调用方（引用装配）本来就按「可能没有」写，但这里以前直接访问属性：
            # 引用一篇已被删掉的文档 = AttributeError = 裸 500，而「这条引用没了」是正常情况。
            return None
        return {
            # `id` 必须回出去：引用面板要能核对「这条证据来自哪篇」，
            # 而只给 title/source 时任何核对都得靠文件名猜（基准那一层就是这么被迫做的）。
            "id": str(document.id),
            "title": document.title,
            "uploader": document.uploader,
            "source": (document.meta or {}).get("source", ""),
            "created_at": document.created_at.isoformat() if document.created_at else None,
            **version_snapshot(document),
        }

    async def document_update_meta_service(self, document_id: UUID, meta: dict):
        result = await self.relation_db.execute(
            select(Document).where(Document.id == document_id)
        )
        document = result.scalar_one_or_none()
        if not document:
            raise HTTPException(status_code=404, detail="Document not found")
        document.meta = {**(document.meta or {}), **meta}
        await self.relation_db.commit()
        await self.relation_db.refresh(document)
        return document

    async def chunk_create_service(
        self,
        doc_id: UUID,
        content: str,
        *,
        inherit_acl: bool = True,
        acl_anchor: dict | None = None,
        section_path: str | None = None,
        ordinal: int | None = None,
        page: int | None = None,
        content_hash: str | None = None,
    ):
        chunk = DocumentChunk(
            doc_id=doc_id,
            content=content,
            inherit_acl=bool(inherit_acl),
            acl_anchor=dict(acl_anchor or {}),
            section_path=(str(section_path)[:512] if section_path else None),
            ordinal=ordinal,
            page=page,
            content_hash=content_hash or chunk_content_hash(content),
        )
        self.relation_db.add(chunk)
        await self.relation_db.commit()
        await self.relation_db.refresh(chunk)
        return chunk

    async def chunk_get_by_document_service(
        self, doc_id: UUID, accuracy: bool = False, chunk_id: int = 0
    ):
        if accuracy:
            result = await self.relation_db.execute(
                select(DocumentChunk).where(
                    DocumentChunk.doc_id == doc_id,
                    DocumentChunk.id == chunk_id,
                )
            )
            return result.scalars().all()
        else:
            result = await self.relation_db.execute(
                select(DocumentChunk).where(DocumentChunk.doc_id == doc_id)
            )
            return result.scalars().all()

    async def chunk_ownership_service(self, doc_id: UUID, chunk_id: int):
        """确认分块属于这篇文档，顺带拿齐写操作要用的归属信息。

        分块的键是全局自增 id，只按 chunk_id 查会让 A 文档的接口改到 B 文档的分块 ——
        跨集合、跨租户都能命中。所有分块写路由都必须先过这里。
        """
        result = await self.relation_db.execute(
            select(
                DocumentChunk.id,
                DocumentChunk.content,
                DocumentChunk.enabled,
                Document.title,
                Collection.name,
                Database.name,
            )
            .join(Document, Document.id == DocumentChunk.doc_id)
            .join(Collection, Collection.id == Document.collection_id)
            .join(Database, Database.id == Collection.database_id)
            .where(DocumentChunk.doc_id == doc_id, DocumentChunk.id == chunk_id)
        )
        row = result.first()
        if not row:
            raise HTTPException(status_code=404, detail="分块不存在")
        cid, content, enabled, title, collection_name, database_name = row
        return {
            "chunk_id": cid,
            "content": content,
            "enabled": enabled,
            "document_title": title,
            "collection_name": collection_name,
            "database_name": database_name,
        }

    async def chunk_set_enabled_service(self, doc_id: UUID, chunk_id: int, enabled: bool):
        await self.relation_db.execute(
            update(DocumentChunk)
            .where(DocumentChunk.doc_id == doc_id, DocumentChunk.id == chunk_id)
            .values(enabled=enabled)
        )
        await self.relation_db.commit()
        return {"document_id": str(doc_id), "chunk_id": chunk_id, "enabled": enabled}

    async def document_set_enabled_service(self, doc_id: UUID, enabled: bool):
        """整篇文档启用/停用 = 一次批量更新它的分块。

        不给 Document 单独再存一个开关：两处都能表达同一件事时必然出现
        「文档停用但分块启用」这种没人定义过行为的组合。
        分块那一份是唯一事实，界面要的文档级开关只是它的快捷方式。
        """
        result = await self.relation_db.execute(
            update(DocumentChunk)
            .where(DocumentChunk.doc_id == doc_id)
            .values(enabled=enabled)
        )
        await self.relation_db.commit()
        return {"document_id": str(doc_id), "enabled": enabled, "changed": result.rowcount}

    async def chunk_touch_service(self, doc_id: UUID, content: str, chunk_id: int):
        """只改正文与内容锚点；向量的替换由路由层负责（顺序：先向量成功再落 PG）。"""
        from src.relation.chunk_acl import content_anchor  # noqa: PLC0415

        await self.relation_db.execute(
            update(DocumentChunk)
            .where(DocumentChunk.doc_id == doc_id, DocumentChunk.id == chunk_id)
            .values(
                content=content,
                acl_anchor=content_anchor(content),
                content_hash=chunk_content_hash(content),
            )
        )
        await self.relation_db.commit()

    async def chunk_delete_row_service(self, doc_id: UUID, chunk_id: int):
        from src.user.permissions.authz import purge_resource_relations  # noqa: PLC0415
        from src.user.permissions.service import PermissionService  # noqa: PLC0415

        perm = PermissionService(self.relation_db)
        info = await perm._chunk_info(doc_id, chunk_id)
        tenant_id = (
            info["document"]["collection"]["tenant_id"] if info is not None else None
        )
        if tenant_id is not None:
            await purge_resource_relations(
                self.relation_db,
                tenant_id=tenant_id,
                resource_type="chunk",
                resource_ids=[PermissionService.chunk_resource_id(str(doc_id), chunk_id)],
            )
        await self.relation_db.execute(
            delete(DocumentChunk).where(
                DocumentChunk.doc_id == doc_id, DocumentChunk.id == chunk_id
            )
        )
        await self.relation_db.commit()

    async def pending_review_count_by_document(self, doc_ids) -> dict[str, int]:
        ids = [doc_id for doc_id in doc_ids if doc_id is not None]
        if not ids:
            return {}
        result = await self.relation_db.execute(
            select(DocumentChunk.doc_id, func.count())
            .where(
                DocumentChunk.doc_id.in_(ids),
                DocumentChunk.acl_anchor["pending_review"].astext == "true",
            )
            .group_by(DocumentChunk.doc_id)
        )
        return {str(doc_id): int(count) for doc_id, count in result.all()}

    async def chunk_acl_rows_by_collection_service(self, collection_id: int):
        """集合内分块级 ACL 摘要（只取需要判断独立分块的字段）。"""
        result = await self.relation_db.execute(
            select(
                DocumentChunk.doc_id,
                DocumentChunk.id,
                DocumentChunk.enabled,
                DocumentChunk.inherit_acl,
            )
            .join(Document, Document.id == DocumentChunk.doc_id)
            .where(Document.collection_id == collection_id)
        )
        return result.all()

    async def chunk_stats_by_collection_service(self, collection_id: int):
        """每个文档 (总块数, 参与检索的块数)，一次查询。

        文档 meta 里那个 chunk_count 是上传时写的一次性数字，删掉一块之后它不会自己变小 ——
        界面上的计数必须现算，不能信那个字段。
        """
        result = await self.relation_db.execute(
            select(
                DocumentChunk.doc_id,
                func.count().label("total"),
                func.count().filter(DocumentChunk.enabled.is_(True)).label("enabled"),
            )
            .join(Document, Document.id == DocumentChunk.doc_id)
            .where(Document.collection_id == collection_id)
            .group_by(DocumentChunk.doc_id)
        )
        return {
            str(row.doc_id): {"total": row.total, "enabled": row.enabled}
            for row in result.all()
        }


def get_document_service(relation_db: AsyncSession = Depends(get_relation_db)):
    return DocumentService(relation_db=relation_db)
