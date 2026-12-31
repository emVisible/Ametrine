"""共享 ContextResolver 与 Build 的 KB 只读查询/引用候选。

Build 默认不注入个人 brief/账本/全量 KB；只有用户显式选中的 ContextRef 才解析、
校验权限、按预算截断，并记录来源 hash 与时间。
"""

from __future__ import annotations

import functools
import hashlib
import ipaddress
import os
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse
from uuid import UUID

import anyio
from fastapi import HTTPException
from sqlalchemy import or_, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from src.context_taint import normalize_pair, static_ref_trust, summarize_taint
from src.models import (
    Artifact,
    BuildEvent,
    BuildSession,
    BuildWorkspace,
    Collection,
    Database,
    Document,
    DocumentChunk,
)
from src.relation.documents.versioning import (
    DocumentFilter,
    document_filter_clause,
    document_is_active,
)
from src.user.permissions.service import PermissionService, accessible_database_ids

from . import files, local_refs

ALLOWED_REF_TYPES = (
    "kb_database",
    "kb_collection",
    "kb_document",
    "doc",
    "chunk",
    "build_session",
    "build_artifact",
    "attachment",
    "url",
    "personal_quote",
    "memory_item",
    "local_file",
    "local_dir",
    "workspace_file",
)
MAX_REFS = 20
DEFAULT_CONTEXT_BUDGET_CHARS = 16000
DEFAULT_PER_REF_CHARS = 6000


def context_budget_chars() -> int:
    raw = os.environ.get("AMETRINE_BUILD_CONTEXT_BUDGET_CHARS")
    if raw is None:
        return DEFAULT_CONTEXT_BUDGET_CHARS
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_CONTEXT_BUDGET_CHARS
    return value if value > 0 else DEFAULT_CONTEXT_BUDGET_CHARS


def _hash_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sanitize_ref(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise HTTPException(status_code=422, detail="context_refs 每项必须是对象")
    kind = str(raw.get("type") or "")
    if kind not in ALLOWED_REF_TYPES:
        raise HTTPException(status_code=422, detail=f"不支持的引用类型：{kind or '(空)'}")
    out: dict[str, Any] = {"type": kind}
    keys_by_type = {
        "kb_database": ("name", "database_name", "description"),
        "kb_collection": ("database_name", "collection_name", "name"),
        "kb_document": ("document_id", "id", "title", "database_name", "collection_name"),
        "doc": ("document_id", "id", "title", "database_name", "collection_name"),
        "chunk": ("document_id", "id", "chunk_id", "title"),
        "build_session": ("session_id",),
        "build_artifact": ("artifact_id", "path", "session_id", "title"),
        "attachment": ("name", "text", "mime_type", "size"),
        "url": ("url", "title", "text"),
        "personal_quote": ("event_id",),
        "memory_item": ("memory_id",),
        "local_file": ("root_id", "path"),
        "local_dir": ("root_id", "path"),
        "workspace_file": ("workspace_id", "path", "title"),
    }
    for key in keys_by_type[kind]:
        value = raw.get(key)
        if isinstance(value, str) and value.strip():
            limit = 20000 if key == "text" else 1024
            out[key] = value.strip()[:limit]
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            out[key] = value
    if kind in ("kb_document", "doc") and "document_id" not in out and "id" in out:
        out["document_id"] = out.pop("id")
    if kind == "chunk":
        if "document_id" not in out and "id" in out:
            out["document_id"] = out.pop("id")
        if "chunk_id" in out:
            try:
                out["chunk_id"] = int(out["chunk_id"])
            except (TypeError, ValueError) as exc:
                raise HTTPException(status_code=422, detail="chunk_id 不合法") from exc
    if kind == "build_artifact" and "artifact_id" not in out and "id" in raw:
        if isinstance(raw.get("id"), str):
            out["artifact_id"] = raw["id"].strip()
    if kind == "kb_database" and "name" not in out and "database_name" in out:
        out["name"] = out.pop("database_name")
    if kind == "kb_collection" and "collection_name" not in out and "name" in out:
        out["collection_name"] = out.pop("name")
    if kind in ("local_file", "local_dir"):
        if not out.get("root_id"):
            raise HTTPException(status_code=422, detail="本地资料夹引用缺少 root_id")
        raw_path = raw.get("path")
        if raw_path is not None and not isinstance(raw_path, str):
            raise HTTPException(status_code=422, detail="本地资料夹引用 path 不合法")
        clean_path = str(out.get("path") or "")
        if kind == "local_file" and not clean_path:
            raise HTTPException(status_code=422, detail="本地文件引用缺少 path")
        out["path"] = clean_path
    if kind == "workspace_file":
        if not out.get("workspace_id") or not out.get("path"):
            raise HTTPException(status_code=422, detail="工作区文件引用缺少 workspace_id 或 path")
    return out


class ContextResolver:
    def __init__(self, relation_db: AsyncSession):
        self.relation_db = relation_db
        self.permissions = PermissionService(relation_db)

    async def resolve(
        self,
        user,
        refs: list[Any] | None,
        *,
        budget_chars: int | None = None,
        per_ref_chars: int = DEFAULT_PER_REF_CHARS,
    ) -> dict[str, Any]:
        if not refs:
            return {
                "refs": [],
                "text": "",
                "truncated": False,
                "resolved_at": _now_iso(),
                "taint": summarize_taint([]),
            }
        if len(refs) > MAX_REFS:
            raise HTTPException(status_code=422, detail=f"一次最多引用 {MAX_REFS} 项")
        budget = budget_chars or context_budget_chars()
        normalized: list[dict[str, Any]] = []
        blocks: list[str] = []
        trust_entries: list[tuple[str, bool]] = []
        used = 0
        any_truncated = False
        for raw in refs:
            ref = _sanitize_ref(raw)
            label, text, source_hash, trust_level, tainted = await self._resolve_one(user, ref)
            text = (text or "").strip()
            remaining = max(0, budget - used)
            limit = min(per_ref_chars, remaining)
            truncated = len(text) > limit
            if truncated:
                any_truncated = True
                text = text[:limit].rstrip() + ("\n…[已按上下文预算截断]" if limit else "")
            normalized.append(
                {
                    **ref,
                    "label": label[:200],
                    "source_hash": source_hash,
                    "truncated": truncated,
                    "resolved_at": _now_iso(),
                    "trust_level": trust_level,
                    "tainted": bool(tainted),
                }
            )
            trust_entries.append((trust_level, tainted))
            blocks.append(
                f"[引用 {len(normalized)}] {label} ({ref['type']})\nsha256: {source_hash}\n{text}"
            )
            used += len(text)
        return {
            "refs": normalized,
            "text": "\n\n".join(blocks),
            "truncated": any_truncated,
            "resolved_at": _now_iso(),
            "taint": summarize_taint(trust_entries),
        }

    async def _resolve_one(
        self, user, ref: dict[str, Any]
    ) -> tuple[str, str, str, str, bool]:
        kind = ref["type"]
        if kind == "personal_quote":
            return await self._resolve_personal_quote_trust(user, ref)
        if kind == "memory_item":
            return await self._resolve_memory_item_trust(user, ref)
        if kind == "kb_database":
            label, text, digest = await self._resolve_kb_database(user, ref)
        elif kind == "kb_collection":
            label, text, digest = await self._resolve_kb_collection(user, ref)
        elif kind == "kb_document" or kind == "doc":
            label, text, digest = await self._resolve_kb_document(user, ref)
        elif kind == "chunk":
            label, text, digest = await self._resolve_chunk(user, ref)
        elif kind == "build_session":
            label, text, digest = await self._resolve_build_session(user, ref)
        elif kind == "build_artifact":
            label, text, digest = await self._resolve_build_artifact(user, ref)
        elif kind == "attachment":
            label, text, digest = self._resolve_attachment(ref)
        elif kind == "url":
            label, text, digest = self._resolve_url(ref)
        elif kind == "local_file":
            label, text, digest = await self._resolve_local_file(user, ref)
        elif kind == "local_dir":
            label, text, digest = await self._resolve_local_dir(user, ref)
        elif kind == "workspace_file":
            label, text, digest = await self._resolve_workspace_file(user, ref)
        else:
            raise HTTPException(status_code=422, detail=f"不支持的引用类型：{kind}")
        trust_level, tainted = static_ref_trust(kind)
        return label, text, digest, trust_level, tainted

    async def _resolve_kb_database(self, user, ref: dict[str, Any]):
        name = ref.get("name") or ref.get("database_name")
        if not name:
            raise HTTPException(status_code=422, detail="知识库引用缺少 name")
        await self.permissions.require_read_database(user.id, name)
        row = (
            await self.relation_db.execute(
                select(Database).where(Database.name == name)
            )
        ).scalar_one_or_none()
        if row is None:
            raise HTTPException(status_code=404, detail=f"知识库不存在：{name}")
        visible_collections = await self.permissions.accessible_collection_ids(user.id)
        collections = (
            await self.relation_db.execute(
                select(Collection).where(Collection.database_id == row.id).order_by(Collection.name)
            )
        ).scalars().all()
        collections = [col for col in collections if col.id in visible_collections]
        lines = [f"知识库：{row.name}"]
        if row.description:
            lines.append(f"描述：{row.description}")
        lines.append("集合：" + ("、".join(col.name for col in collections) or "（无）"))
        for col in collections[:20]:
            docs = (
                await self.relation_db.execute(
                    select(Document.title, Document.id)
                    .where(
                        Document.collection_id == col.id,
                        document_filter_clause(DocumentFilter()),
                    )
                    .order_by(Document.created_at.desc())
                    .limit(12)
                )
            ).all()
            visible_docs = []
            for title, doc_id in docs:
                if await self.permissions.can_access_document(user.id, doc_id):
                    visible_docs.append(f"{title} ({doc_id})")
            if visible_docs:
                lines.append(f"- {col.name} 的文档：" + "；".join(visible_docs))
        text = "\n".join(lines)
        return f"知识库 {row.name}", text, _hash_text(text)

    async def _resolve_kb_collection(self, user, ref: dict[str, Any]):
        collection_name = ref.get("collection_name") or ref.get("name")
        database_name = ref.get("database_name")
        if not collection_name:
            raise HTTPException(status_code=422, detail="集合引用缺少 collection_name")
        row = (
            await self.relation_db.execute(
                select(Collection, Database.name)
                .join(Database, Database.id == Collection.database_id)
                .where(Collection.name == collection_name)
            )
        ).first()
        if row is None:
            raise HTTPException(status_code=404, detail=f"集合不存在：{collection_name}")
        col, owner_db = row
        if database_name and database_name != owner_db:
            raise HTTPException(status_code=409, detail=f"集合 {collection_name} 不属于知识库 {database_name}")
        await self.permissions.require_read_collection(user.id, collection_name)
        docs = (
            await self.relation_db.execute(
                select(Document.title, Document.id)
                .where(
                    Document.collection_id == col.id,
                    document_filter_clause(DocumentFilter()),
                )
                .order_by(Document.created_at.desc())
                .limit(30)
            )
        ).all()
        visible_docs = []
        for title, doc_id in docs:
            if await self.permissions.can_access_document(user.id, doc_id):
                visible_docs.append(f"{title} ({doc_id})")
        lines = [f"知识库：{owner_db}", f"集合：{collection_name}"]
        if col.description:
            lines.append(f"描述：{col.description}")
        lines.append("文档：" + ("；".join(visible_docs) or "（无）"))
        text = "\n".join(lines)
        return f"集合 {owner_db}/{collection_name}", text, _hash_text(text)

    async def _resolve_kb_document(self, user, ref: dict[str, Any]):
        document_id = ref.get("document_id")
        if not document_id:
            raise HTTPException(status_code=422, detail="文档引用缺少 document_id")
        try:
            uid = UUID(str(document_id))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="文档 ID 不合法") from exc
        if not await self.permissions.can_access_document(user.id, uid):
            raise HTTPException(status_code=403, detail="您无权访问该文档所属知识库")
        doc = await self.relation_db.get(Document, uid)
        if doc is None:
            raise HTTPException(status_code=404, detail="文档不存在")
        if not document_is_active(doc):
            raise HTTPException(
                status_code=403,
                detail="该文档当前不是生效版本或不在有效期内，默认不可引用（历史版本需显式历史查询）",
            )
        chunk_rows = (
            await self.relation_db.execute(
                select(DocumentChunk.id, DocumentChunk.content)
                .where(DocumentChunk.doc_id == uid, DocumentChunk.enabled.is_(True))
                .order_by(DocumentChunk.id.asc())
            )
        ).all()
        chunks = []
        for chunk_id, content in chunk_rows:
            if await self.permissions.can_access_chunk(user.id, uid, int(chunk_id)):
                chunks.append(str(content))
        meta_parts = []
        if getattr(doc, "version_label", None):
            meta_parts.append(f"版本 {doc.version_label}")
        if getattr(doc, "valid_from", None):
            meta_parts.append(f"生效 {str(doc.valid_from)[:10]}")
        header = f"文档：{doc.title}" + (f"（{' · '.join(meta_parts)}）" if meta_parts else "")
        text = header + "\n" + "\n\n".join(chunks)
        digest = str((doc.meta or {}).get("sha256") or _hash_text(text))
        return f"文档 {doc.title}", text, digest

    async def _resolve_chunk(self, user, ref: dict[str, Any]):
        document_id = ref.get("document_id")
        chunk_id = ref.get("chunk_id")
        if not document_id or chunk_id is None:
            raise HTTPException(status_code=422, detail="分块引用需要 document_id 与 chunk_id")
        try:
            uid = UUID(str(document_id))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="文档 ID 不合法") from exc
        if not await self.permissions.can_access_chunk(user.id, uid, int(chunk_id)):
            raise HTTPException(status_code=403, detail="您无权访问该文档分块")
        doc = await self.relation_db.get(Document, uid)
        if doc is None:
            raise HTTPException(status_code=404, detail="文档不存在")
        if not document_is_active(doc):
            raise HTTPException(
                status_code=403,
                detail="该文档当前不是生效版本或不在有效期内，默认不可引用",
            )
        chunk = (
            await self.relation_db.execute(
                select(DocumentChunk).where(
                    DocumentChunk.doc_id == uid,
                    DocumentChunk.id == int(chunk_id),
                    DocumentChunk.enabled.is_(True),
                )
            )
        ).scalar_one_or_none()
        if chunk is None:
            raise HTTPException(status_code=404, detail="分块不存在或已停用")
        section = getattr(chunk, "section_path", None)
        suffix = f" · {section}" if section else ""
        text = f"文档：{doc.title}{suffix} · 分块 {chunk.id}\n{chunk.content or ''}"
        return f"分块 {doc.title}#{chunk.id}", text, _hash_text(text)

    def _resolve_attachment(self, ref: dict[str, Any]):
        text = str(ref.get("text") or "").strip()
        if not text:
            raise HTTPException(status_code=422, detail="附件引用缺少 text")
        name = str(ref.get("name") or "attachment")
        label = f"附件 {name}"
        body = f"附件：{name}\n{text}"
        return label, body, _hash_text(body)

    def _resolve_url(self, ref: dict[str, Any]):
        raw = str(ref.get("url") or "").strip()
        if not raw:
            raise HTTPException(status_code=422, detail="URL 引用缺少 url")
        parsed = urlparse(raw)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise HTTPException(status_code=422, detail="URL 只接受 http/https 绝对地址")
        if parsed.username or parsed.password:
            raise HTTPException(status_code=422, detail="URL 不允许携带凭据")
        host = parsed.hostname.lower()
        if host in ("localhost", "localhost.localdomain"):
            raise HTTPException(status_code=422, detail="URL 不允许指向本机/内网地址")
        try:
            ip = ipaddress.ip_address(host)
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                raise HTTPException(status_code=422, detail="URL 不允许指向本机/内网地址")
        except ValueError:
            pass
        title = str(ref.get("title") or "").strip()
        excerpt = str(ref.get("text") or "").strip()
        lines = [f"URL：{raw}"]
        if title:
            lines.append(f"标题：{title}")
        if excerpt:
            lines.append(excerpt)
        body = "\n".join(lines)
        return f"URL {title or host}", body, _hash_text(body)

    async def _resolve_build_session(self, user, ref: dict[str, Any]):
        sid = ref.get("session_id")
        if not sid:
            raise HTTPException(status_code=422, detail="会话引用缺少 session_id")
        try:
            uid = UUID(str(sid))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="会话 ID 不合法") from exc
        session = await self.relation_db.get(BuildSession, uid)
        if session is None:
            raise HTTPException(status_code=404, detail="构建会话不存在")
        if session.user_id != user.id:
            raise HTTPException(status_code=403, detail="无权引用该构建会话")
        rows = (
            await self.relation_db.execute(
                select(BuildEvent)
                .where(BuildEvent.session_id == uid, BuildEvent.type == "assistant/message")
                .order_by(BuildEvent.seq.desc())
                .limit(3)
            )
        ).scalars().all()
        parts: list[str] = []
        for event in reversed(rows):
            data = (event.payload or {}).get("data") or {}
            text = data.get("text") or ""
            if text:
                parts.append(str(text))
        text = f"构建会话：{session.title}\n" + "\n\n".join(parts[-3:])
        return f"构建会话 {session.title}", text, _hash_text(text)

    async def _resolve_build_artifact(self, user, ref: dict[str, Any]):
        artifact_id = ref.get("artifact_id")
        if not artifact_id:
            raise HTTPException(status_code=422, detail="产物引用缺少 artifact_id")
        try:
            uid = UUID(str(artifact_id))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="产物 ID 不合法") from exc
        artifact = await self.relation_db.get(Artifact, uid)
        if artifact is None:
            raise HTTPException(status_code=404, detail="产物不存在")
        if getattr(artifact, "deleted_at", None) is not None:
            raise HTTPException(status_code=404, detail="产物已移入回收站，请先恢复")
        if artifact.user_id != user.id:
            raise HTTPException(status_code=403, detail="无权引用该产物")
        workspace = await self.relation_db.get(BuildWorkspace, artifact.workspace_id)
        if workspace is None:
            raise HTTPException(status_code=404, detail="产物所属项目不存在")
        try:
            text, digest, truncated = await _read_artifact_text(workspace, artifact.path)
        except files.WorkspaceError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
        if truncated:
            text = text + "\n…[文件内容已截断]"
        return f"产物 {artifact.path}", text, digest or artifact.sha256 or _hash_text(text)

    @staticmethod
    def _row_trust(row: Any) -> tuple[str, bool]:
        return normalize_pair(
            getattr(row, "trust_level", None) or "caution",
            getattr(row, "tainted", False),
            default="caution",
        )

    @staticmethod
    def _deny_untrusted_memory() -> None:
        raise HTTPException(
            status_code=403,
            detail="该记忆来源不可信或已污染，不能引用",
        )

    async def _resolve_memory_item_trust(
        self, user, ref: dict[str, Any]
    ) -> tuple[str, str, str, str, bool]:
        from src.models import PersonalMemoryItem  # noqa: PLC0415
        from src.personal.service import PersonalService  # noqa: PLC0415

        memory_id = str(ref.get("memory_id") or "").strip()
        if not memory_id:
            raise HTTPException(status_code=422, detail="记忆引用缺少 memory_id")
        tenant_id = await PersonalService(self.relation_db).tenant_id(user)
        row = await self.relation_db.get(PersonalMemoryItem, memory_id)
        if row is None or int(row.tenant_id) != int(tenant_id):
            raise HTTPException(status_code=404, detail="记忆不存在")
        if row.status != "active":
            raise HTTPException(
                status_code=403,
                detail="该记忆已撤回/暂不使用/待确认或不在有效状态，不能引用",
            )
        if row.valid_until is not None and row.valid_until <= datetime.now(timezone.utc):
            raise HTTPException(status_code=403, detail="该记忆已过期，不能引用")
        trust_level, tainted = self._row_trust(row)
        if trust_level == "untrusted" or tainted:
            self._deny_untrusted_memory()
        text = " ".join(str(row.text or "").split())
        return (
            f"记忆 {row.memory_type}",
            text,
            str(row.content_hash or _hash_text(text)),
            trust_level,
            tainted,
        )

    async def _resolve_memory_item(self, user, ref: dict[str, Any]):
        label, text, digest, _level, _tainted = await self._resolve_memory_item_trust(user, ref)
        return label, text, digest

    async def _resolve_personal_quote_trust(
        self, user, ref: dict[str, Any]
    ) -> tuple[str, str, str, str, bool]:
        from src.models import PersonalMemoryItem  # noqa: PLC0415
        from src.personal.service import PersonalService  # noqa: PLC0415

        event_id = ref.get("event_id")
        if not event_id:
            raise HTTPException(status_code=422, detail="个人原话引用缺少 event_id")
        service = PersonalService(self.relation_db)
        tenant_id = await service.tenant_id(user)
        row = await service.by_id(tenant_id, event_id)
        now = datetime.now(timezone.utc)
        if row is None:
            # 兼容旧版任务提案：曾把 Memory Core 召回项的 citation_id 误写成
            # personal_quote.event_id。这里按当前有效记忆门解析，仍拒绝跨租户/失效项。
            direct = await self.relation_db.get(PersonalMemoryItem, str(event_id))
            if direct is not None and int(direct.tenant_id) != int(tenant_id):
                direct = None
            if direct is not None:
                if direct.status != "active":
                    raise HTTPException(
                        status_code=403,
                        detail="该记忆已撤回/暂不使用/待确认或不在有效状态，不能引用",
                    )
                if direct.valid_until is not None and direct.valid_until <= now:
                    raise HTTPException(status_code=403, detail="该记忆已过期，不能引用")
                trust_level, tainted = self._row_trust(direct)
                if trust_level == "untrusted" or tainted:
                    self._deny_untrusted_memory()
                text = " ".join(str(direct.text or "").split())
                return (
                    f"记忆 {direct.memory_type}",
                    text,
                    str(direct.content_hash or _hash_text(text)),
                    trust_level,
                    tainted,
                )
            matches = (
                await self.relation_db.execute(
                    select(PersonalMemoryItem).where(
                        PersonalMemoryItem.tenant_id == int(tenant_id),
                        PersonalMemoryItem.evidence.contains([{"source_id": event_id}]),
                    )
                )
            ).scalars().all()
            valid_active = [
                item
                for item in matches
                if item.status == "active"
                and (item.valid_until is None or item.valid_until > now)
            ]
            if not valid_active:
                if matches:
                    raise HTTPException(
                        status_code=403,
                        detail="该记忆已撤回/暂不使用/待确认或不在有效状态，不能引用",
                    )
                raise HTTPException(status_code=404, detail="个人原话不存在")
            admitted = None
            for item in valid_active:
                level, flagged = self._row_trust(item)
                if level != "untrusted" and not flagged:
                    admitted = (item, level, flagged)
                    break
            if admitted is None:
                self._deny_untrusted_memory()
            active, trust_level, tainted = admitted
            text = " ".join(str(active.text or "").split())
            return (
                f"记忆 {active.memory_type}",
                text,
                str(active.content_hash or _hash_text(text)),
                trust_level,
                tainted,
            )
        # 解析边界先看 Memory Core 投影：撤回/候选/屏蔽/替代/过期/污染件一律 fail-closed。
        projected = (
            await self.relation_db.execute(
                select(PersonalMemoryItem).where(
                    PersonalMemoryItem.tenant_id == tenant_id,
                    PersonalMemoryItem.evidence.contains([{"source_id": event_id}]),
                )
            )
        ).scalars().all()
        trust_level, tainted = "trusted", False
        if projected:
            valid_active = [
                item
                for item in projected
                if item.status == "active"
                and (item.valid_until is None or item.valid_until > now)
            ]
            if not valid_active:
                raise HTTPException(
                    status_code=403,
                    detail="该记忆已撤回/暂不使用/待确认或不在有效状态，不能引用",
                )
            admitted = None
            for item in valid_active:
                level, flagged = self._row_trust(item)
                if level != "untrusted" and not flagged:
                    admitted = (level, flagged)
                    break
            if admitted is None:
                self._deny_untrusted_memory()
            trust_level, tainted = admitted
        else:
            # 兼容迁移期尚未投影的旧账本：解析边界仍复核记忆门。
            from src.personal.memory import survey  # noqa: PLC0415

            held = {
                item["event_id"]
                for item in survey(await service.payloads(tenant_id))["items"]
            }
            if event_id not in held:
                raise HTTPException(
                    status_code=403,
                    detail="该记忆当前不成立或不在记忆门内，不能引用",
                )
        text = str(row.get("text") or "")
        return (
            f"个人原话 {event_id}",
            text,
            str(row.get("hash") or _hash_text(text)),
            trust_level,
            tainted,
        )

    async def _resolve_personal_quote(self, user, ref: dict[str, Any]):
        label, text, digest, _level, _tainted = await self._resolve_personal_quote_trust(
            user, ref
        )
        return label, text, digest

    async def _resolve_local_file(self, user, ref: dict[str, Any]):
        root = await local_refs.LocalReferenceService(self.relation_db).active_root(
            user, ref.get("root_id")
        )
        rel = str(ref.get("path") or "")
        if not rel:
            raise HTTPException(status_code=422, detail="本地文件引用缺少 path")
        return await anyio.to_thread.run_sync(
            functools.partial(
                local_refs.file_context_payload,
                root.path,
                root.name,
                str(root.id),
                rel,
            )
        )

    async def _resolve_workspace_file(self, user, ref: dict[str, Any]):
        from . import workspace_access  # noqa: PLC0415

        workspace = await workspace_access.load_workspace(
            self.relation_db, user, str(ref.get("workspace_id")), permission="read"
        )
        rel = str(ref.get("path") or "")
        try:
            data = files.read_content(workspace, rel)
        except files.WorkspaceError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
        if data.get("binary"):
            text = "（二进制文件，未内联内容）"
        elif data.get("truncated"):
            text = str(data.get("content") or "") + "\n…[文件过大已截断]"
        else:
            text = str(data.get("content") or "")
        label = f"工作区文件 {workspace.name}/{rel}"
        return label, text, _hash_text(text)

    async def _resolve_local_dir(self, user, ref: dict[str, Any]):
        root = await local_refs.LocalReferenceService(self.relation_db).active_root(
            user, ref.get("root_id")
        )
        rel = str(ref.get("path") or "")
        return await anyio.to_thread.run_sync(
            functools.partial(
                local_refs.dir_context_payload,
                root.path,
                root.name,
                str(root.id),
                rel,
            )
        )


async def _read_artifact_text(workspace, relative: str) -> tuple[str, str, bool]:
    import functools

    import anyio

    return await anyio.to_thread.run_sync(
        functools.partial(files.read_text_for_context, workspace, relative, max_bytes=6000)
    )


async def list_ref_candidates(
    db: AsyncSession,
    user,
    *,
    workspace_id: str | None = None,
    q: str = "",
) -> dict[str, Any]:
    ids = await accessible_database_ids(db, user.id)
    needle = (q or "").strip()
    db_q = select(Database)
    if ids is not None:
        if not ids:
            db_q = None
        else:
            db_q = db_q.where(Database.id.in_(ids))
    databases = (
        (await db.execute(db_q.order_by(Database.name).limit(50))).scalars().all()
        if db_q is not None
        else []
    )
    col_q = select(Collection, Database.name).join(Database, Database.id == Collection.database_id)
    if ids is not None:
        col_q = col_q.where(Collection.database_id.in_(ids)) if ids else col_q.where(False)
    visible_collections = await PermissionService(db).accessible_collection_ids(user.id)
    collections = [
        row for row in (await db.execute(col_q.order_by(Database.name, Collection.name))).all()
        if row[0].id in visible_collections
    ]
    documents = []
    if visible_collections:
        doc_q = (
            select(
                Document.id,
                Document.title,
                Collection.name,
                Database.name,
                Collection.id,
            )
            .join(Collection, Collection.id == Document.collection_id)
            .join(Database, Database.id == Collection.database_id)
            .where(
                Collection.id.in_(visible_collections),
                document_filter_clause(DocumentFilter()),
            )
        )
        if needle:
            doc_q = doc_q.where(Document.title.ilike(f"%{_escape_like(needle)}%", escape="\\"))
        rows = (
            await db.execute(doc_q.order_by(Document.created_at.desc()).limit(50))
        ).all()
        perm = PermissionService(db)
        documents = []
        for doc_id, title, col_name, db_name, cid in rows:
            if cid not in visible_collections:
                continue
            if not await perm.can_access_document(user.id, doc_id):
                continue
            documents.append((doc_id, title, col_name, db_name))
    art_q = select(Artifact).where(
        Artifact.user_id == user.id,
        Artifact.deleted_at.is_(None),
    )
    if workspace_id:
        try:
            art_q = art_q.where(Artifact.workspace_id == UUID(str(workspace_id)))
        except ValueError:
            pass
    if needle:
        art_q = art_q.where(Artifact.path.ilike(f"%{_escape_like(needle)}%", escape="\\"))
    artifacts = (await db.execute(art_q.order_by(Artifact.created_at.desc()).limit(50))).scalars().all()
    workspace_files: list[dict[str, Any]] = []
    if workspace_id:
        try:
            from . import workspace_access  # noqa: PLC0415

            ws_row = await workspace_access.load_workspace(
                db, user, str(workspace_id), permission="read"
            )
            tree = files.read_tree(ws_row, "")
        except Exception:  # noqa: BLE001 无权限/路径失效时只返回其余候选
            tree = {"children": []}
        stack = list(tree.get("children") or [])
        while stack and len(workspace_files) < 100:
            node = stack.pop(0)
            if node.get("kind") == "dir":
                stack.extend(node.get("children") or [])
                continue
            path = str(node.get("path") or "")
            if needle and needle.lower() not in path.lower():
                continue
            workspace_files.append(
                {
                    "type": "workspace_file",
                    "workspace_id": str(workspace_id),
                    "path": path,
                    "title": path,
                    "label": path,
                }
            )
    return {
        "workspace_files": workspace_files,
        "databases": [
            {"type": "kb_database", "name": row.name, "description": row.description or "", "label": row.name}
            for row in databases
            if not needle or needle.lower() in f"{row.name} {row.description or ''}".lower()
        ],
        "collections": [
            {
                "type": "kb_collection",
                "database_name": db_name,
                "collection_name": col.name,
                "description": col.description or "",
                "label": f"{db_name}/{col.name}",
            }
            for col, db_name in collections
            if not needle or needle.lower() in f"{db_name}/{col.name} {col.description or ''}".lower()
        ],
        "documents": [
            {
                "type": "kb_document",
                "document_id": str(doc_id),
                "title": title,
                "database_name": db_name,
                "collection_name": col_name,
                "label": title,
            }
            for doc_id, title, col_name, db_name in documents
        ],
        "artifacts": [
            {
                "type": "build_artifact",
                "artifact_id": str(row.id),
                "path": row.path,
                "title": row.title,
                "session_id": str(row.session_id),
                "label": row.path,
            }
            for row in artifacts
        ],
    }


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


async def kb_list(
    db: AsyncSession,
    user,
    *,
    database_name: str | None = None,
    collection_name: str | None = None,
) -> dict[str, Any]:
    perm = PermissionService(db)
    if collection_name:
        row = (
            await db.execute(
                select(Collection, Database.name)
                .join(Database, Database.id == Collection.database_id)
                .where(Collection.name == collection_name)
            )
        ).first()
        if row is None:
            raise HTTPException(status_code=404, detail="Collection not found")
        col, owner_db = row
        if database_name and database_name != owner_db:
            raise HTTPException(status_code=409, detail="集合不属于指定知识库")
        await perm.require_read_collection(user.id, collection_name)
        docs = (
            await db.execute(
                select(Document.id, Document.title)
                .where(
                    Document.collection_id == col.id,
                    document_filter_clause(DocumentFilter()),
                )
                .order_by(Document.created_at.desc())
                .limit(100)
            )
        ).all()
        docs = [row for row in docs if await perm.can_access_document(user.id, row[0])]
        return {
            "database_name": owner_db,
            "collection_name": collection_name,
            "documents": [{"document_id": str(i), "title": t} for i, t in docs],
        }
    if database_name:
        await perm.require_read_database(user.id, database_name)
        row = (await db.execute(select(Database).where(Database.name == database_name))).scalar_one_or_none()
        if row is None:
            raise HTTPException(status_code=404, detail="Database not found")
        visible_collections = await perm.accessible_collection_ids(user.id)
        cols = (
            await db.execute(select(Collection).where(Collection.database_id == row.id).order_by(Collection.name))
        ).scalars().all()
        cols = [col for col in cols if col.id in visible_collections]
        docs = (
            await db.execute(
                select(Document.id, Document.title, Collection.name)
                .join(Collection, Collection.id == Document.collection_id)
                .where(Collection.database_id == row.id)
                .order_by(Document.created_at.desc())
                .limit(100)
            )
        ).all()
        filtered_docs = []
        for i, t, c in docs:
            if await perm.can_access_document(user.id, i):
                filtered_docs.append({"document_id": str(i), "title": t, "collection_name": c})
        return {
            "database_name": database_name,
            "collections": [col.name for col in cols],
            "documents": filtered_docs,
        }
    return await list_ref_candidates(db, user)


async def kb_search(
    db: AsyncSession,
    user,
    *,
    database_name: str,
    collection_name: str,
    query: str,
    limit: int = 5,
    vector_document_service=None,
    llm_service=None,
) -> dict[str, Any]:
    text = (query or "").strip()
    if not text:
        raise HTTPException(status_code=422, detail="检索词不能为空")
    limit = max(1, min(int(limit or 5), 20))
    perm = PermissionService(db)
    row = (
        await db.execute(
            select(Collection, Database.name)
            .join(Database, Database.id == Collection.database_id)
            .where(Collection.name == collection_name)
        )
    ).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Collection not found")
    col, owner_db = row
    if owner_db != database_name:
        raise HTTPException(status_code=409, detail=f"集合 {collection_name} 属于知识库 {owner_db}")
    await perm.require_read_source(user.id, database_name, collection_name)
    if llm_service is not None and vector_document_service is not None:
        from src.relation.documents.service import DocumentService as RelationDocumentService  # noqa: PLC0415
        from src.retrieval.service import RetrievalService  # noqa: PLC0415
        from src.relation.documents.versioning import DocumentFilter  # noqa: PLC0415

        result = await RetrievalService(
            llm_service=llm_service,
            document_service=vector_document_service,
            relation_db=db,
            relation_docs=RelationDocumentService(db),
        ).retrieve(
            query=text,
            sources=[{"database_name": database_name, "collection_name": collection_name}],
            user_id=user.id,
            permission_service=perm,
            document_filter=DocumentFilter(),
            limit=limit,
        )
        rows = result.results(limit=limit)
        normalized = []
        for item in rows:
            normalized.append(
                {
                    "database_name": database_name,
                    "collection_name": collection_name,
                    "doc_id": item.get("doc_id"),
                    "title": item.get("title"),
                    "chunk_id": item.get("chunk_id"),
                    "text": item.get("text"),
                    "score": item.get("relevance_score"),
                    **(
                        {
                            "version_label": item.get("version_label"),
                            "status": item.get("status"),
                            "valid_from": item.get("valid_from"),
                            "valid_to": item.get("valid_to"),
                            "domain": item.get("domain"),
                            "language": item.get("language"),
                        }
                        if item.get("version_label") or item.get("status")
                        else {}
                    ),
                }
            )
        return {
            "database_name": database_name,
            "collection_name": collection_name,
            "query": text,
            "results": normalized,
            "degraded": result.degraded,
        }
    if vector_document_service is not None:
        from src.vector.documents.acl import build_source_filters  # noqa: PLC0415

        filters = await build_source_filters(
            perm, user.id, [(database_name, collection_name)]
        )
        hits = await vector_document_service.document_query_service(
            database_name=database_name,
            collection_name=collection_name,
            data=text,
            limit=min(max(limit * 3, limit), 80),
            filter_expr=filters.get((database_name, collection_name)),
        )
        pairs: list[tuple[UUID, int]] = []
        for hit in hits:
            try:
                pairs.append((UUID(str(hit.get("doc_id"))), int(hit.get("chunk_id"))))
            except (ValueError, TypeError):
                continue
        rows = []
        if pairs:
            rows = (
                await db.execute(
                    select(DocumentChunk.doc_id, DocumentChunk.id, DocumentChunk.content, Document.title)
                    .join(Document, Document.id == DocumentChunk.doc_id)
                    .where(
                        DocumentChunk.enabled.is_(True),
                        tuple_(DocumentChunk.doc_id, DocumentChunk.id).in_(pairs),
                    )
                )
            ).all()
        texts = {
            f"{str(doc_id)}:{chunk_id}": (content, title)
            for doc_id, chunk_id, content, title in rows
        }
        results = []
        for hit in hits:
            key = f"{hit.get('doc_id')}:{hit.get('chunk_id')}"
            content, title = texts.get(key, (None, None))
            if content is None:
                continue
            try:
                allowed = await perm.can_access_chunk(
                    user.id, UUID(str(hit.get("doc_id"))), int(hit.get("chunk_id"))
                )
            except (ValueError, TypeError):
                allowed = False
            if not allowed:
                continue
            results.append(
                {
                    "database_name": database_name,
                    "collection_name": collection_name,
                    "doc_id": hit.get("doc_id"),
                    "title": title,
                    "chunk_id": hit.get("chunk_id"),
                    "text": content,
                    "score": hit.get("distance", hit.get("score")),
                }
            )
        return {
            "database_name": database_name,
            "collection_name": collection_name,
            "query": text,
            "results": results,
        }
    terms = [part for part in text.split() if part][:6] or [text]
    like_conds = [
        DocumentChunk.content.ilike(f"%{_escape_like(term)}%", escape="\\")
        for term in terms
    ]
    rows = (
        await db.execute(
            select(
                DocumentChunk.doc_id,
                DocumentChunk.id,
                DocumentChunk.content,
                Document.title,
            )
            .join(Document, Document.id == DocumentChunk.doc_id)
            .where(
                Document.collection_id == col.id,
                DocumentChunk.enabled.is_(True),
                or_(*like_conds),
            )
            .order_by(DocumentChunk.id.desc())
            .limit(limit)
        )
    ).all()
    results = []
    for doc_id, chunk_id, content, title in rows:
        if await perm.can_access_chunk(user.id, doc_id, int(chunk_id)):
            results.append(
                {
                    "database_name": database_name,
                    "collection_name": collection_name,
                    "doc_id": str(doc_id),
                    "title": title,
                    "chunk_id": chunk_id,
                    "text": content,
                    "score": None,
                }
            )
    return {
        "database_name": database_name,
        "collection_name": collection_name,
        "query": text,
        "results": results,
    }
