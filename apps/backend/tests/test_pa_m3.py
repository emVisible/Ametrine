"""PA M3: prompt versioning/audit + extended ContextRef/chunk/attachment/url + context pagination."""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.build.context import ContextResolver
from src.config import postgre_addr
from src.models import (
    Base,
    BuildWorkspace,
    Collection,
    Database,
    Document,
    DocumentChunk,
    PluginAudit,
    Role,
    User,
    UserDatabasePermission,
)
from src.pa.dto import PromptPreviewIn, PromptRollbackIn, PromptVersionIn, TaskSpecIn
from src.pa.service import PaTaskService


async def _noop_record(**kwargs):
    return None


def _with_db(monkeypatch, callback):
    from src.build import service as build_service_module

    monkeypatch.setattr(build_service_module.activity, "record", _noop_record)
    schema = f"test_pa_m3_{uuid.uuid4().hex[:8]}"
    base = make_url(postgre_addr)
    admin = create_async_engine(base, poolclass=None)
    engine = create_async_engine(
        base,
        connect_args={"server_settings": {"search_path": f"{schema},public"}},
    )
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async def run():
        async with admin.begin() as conn:
            await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
        try:
            async with engine.begin() as conn:
                await conn.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
                await conn.run_sync(
                    lambda sync_conn: Base.metadata.create_all(
                        sync_conn, checkfirst=False
                    )
                )
            return await callback(factory)
        finally:
            await engine.dispose()
            async with admin.begin() as conn:
                await conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            await admin.dispose()

    return asyncio.run(run())


class FakeSupervisor:
    def __init__(self):
        self.started = []

    async def start_turn(self, user, session_id, prompt, attachments=None, *, mode="queue", **kwargs):
        self.started.append({"prompt": prompt, "mode": mode, **kwargs})
        return {"run_id": str(uuid.uuid4()), "session_id": session_id}


async def _seed(factory, tmp_path: Path):
    async with factory() as db:
        db.add(Role(id=1, name="user"))
        await db.flush()
        user = User(
            name=f"pa3-{uuid.uuid4().hex[:6]}",
            password="x",
            role_id=1,
            is_active=True,
            token_version=0,
        )
        other = User(
            name=f"pa3-other-{uuid.uuid4().hex[:6]}",
            password="x",
            role_id=1,
            is_active=True,
            token_version=0,
        )
        db.add_all([user, other])
        await db.flush()
        db_name = f"pa3-kb-{uuid.uuid4().hex[:6]}"
        database = Database(name=db_name, description="PA3 KB")
        db.add(database)
        await db.flush()
        collection = Collection(name=f"pa3-col-{uuid.uuid4().hex[:6]}", database_id=database.id)
        db.add(collection)
        await db.flush()
        doc = Document(
            id=uuid.uuid4(),
            title="pa3-guide.md",
            uploader=user.name,
            collection_id=collection.id,
            meta={"sha256": "doc-sha"},
        )
        db.add(doc)
        await db.flush()
        c1 = DocumentChunk(doc_id=doc.id, content="chunk one secret context", enabled=True)
        c2 = DocumentChunk(doc_id=doc.id, content="disabled chunk", enabled=False)
        db.add_all([c1, c2])
        db.add(
            UserDatabasePermission(
                user_id=user.id,
                database_id=database.id,
                can_read=True,
                can_write=False,
                can_manage=False,
            )
        )
        ws = BuildWorkspace(
            user_id=user.id,
            name="PA3 Repo",
            path=str(tmp_path),
            root_path=str(tmp_path),
            slug=f"pa3-{uuid.uuid4().hex[:6]}",
            capabilities={},
            meta={"managed": True},
        )
        ws_other = BuildWorkspace(
            user_id=other.id,
            name="PA3 Other",
            path=str(tmp_path / "other"),
            root_path=str(tmp_path / "other"),
            slug=f"pa3-other-{uuid.uuid4().hex[:6]}",
            capabilities={},
            meta={"managed": True},
        )
        (tmp_path / "other").mkdir(parents=True, exist_ok=True)
        db.add_all([ws, ws_other])
        await db.commit()
        for row in (user, other, doc, c1, c2, ws, ws_other, database, collection):
            await db.refresh(row)
        return SimpleNamespace(
            user=user,
            other=other,
            doc=doc,
            c1=c1,
            c2=c2,
            workspace=ws,
            other_workspace=ws_other,
            database=database,
            collection=collection,
        )


def test_pa_prompt_versions_conflict_preview_diff_rollback_and_task_audit(monkeypatch, tmp_path):
    async def run(factory):
        seed = await _seed(factory, tmp_path)
        async with factory() as db:
            user = await db.get(User, seed.user.id)
            service = PaTaskService(db)
            v1 = await service.create_prompt_version(
                user,
                PromptVersionIn(
                    scope="default",
                    content=[
                        {"title": "Rule", "text": "Always verify before claiming done."},
                        {"title": "Scope", "text": "Keep changes minimal."},
                    ],
                    note="initial",
                    base_revision=0,
                ),
            )
            assert v1["version"] == 1 and v1["is_default"] is True
            assert "Always verify" in v1["text"]

            v2 = await service.create_prompt_version(
                user,
                PromptVersionIn(
                    scope="default",
                    content={"sections": [
                        {"title": "Rule", "text": "Verify with tests before claiming done."},
                        {"title": "Scope", "text": "Keep changes minimal."},
                    ]},
                    note="tighten rule",
                    base_revision=1,
                ),
            )
            assert v2["version"] == 2 and v2["base_revision"] == 1

            # baseRevision 冲突 409（旧基线/内容相同都拒）
            with pytest.raises(HTTPException) as conflict:
                await service.create_prompt_version(
                    user,
                    PromptVersionIn(content="new text", base_revision=1),
                )
            assert conflict.value.status_code == 409
            with pytest.raises(HTTPException) as same:
                await service.create_prompt_version(
                    user,
                    PromptVersionIn(content=v2["content"], base_revision=2),
                )
            assert same.value.status_code == 409

            preview = await service.preview_prompt(
                user, PromptPreviewIn(content="Verify with tests before claiming done.")
            )
            assert preview["same_as_default"] is False
            assert "Verify with tests before claiming done." in preview["diff"]
            assert "-## Scope" in preview["diff"]
            preview_v1 = await service.preview_prompt(user, PromptPreviewIn(version=1))
            assert preview_v1["version"] == 1 and preview_v1["same_as_default"] is False

            diff = await service.diff_prompt(user, "default", 1, 2)
            assert "Verify with tests" in diff["diff"]

            rolled = await service.rollback_prompt(
                user, PromptRollbackIn(scope="default", version=1, note="back to v1")
            )
            assert rolled["version"] == 3 and rolled["is_default"] is True
            assert rolled["text"] == v1["text"]
            listed = await service.list_prompts(user, "default")
            assert listed["default_version"] == 3
            assert listed["latest_version"] == 3
            assert [item["version"] for item in listed["items"]] == [3, 2, 1]
            audits = (
                await db.execute(select(PluginAudit).where(PluginAudit.profile == "pa-prompt"))
            ).scalars().all()
            assert len(audits) == 3
            assert {a.action for a in audits} == {"prompt_version", "prompt_rollback"}

            # 任务记录使用的 prompt revision，模型提示里带该版本内容，并记录只读技能/AGENTS 根
            sup = FakeSupervisor()
            task = await service._create_task(
                user,
                TaskSpecIn(
                    title="Prompt audit",
                    goal="Use active prompt",
                    project_ref={"project_id": str(seed.workspace.id)},
                ),
                start=True,
                supervisor=sup,
            )
            detail = await service.get_task(user, str(task.id))
            assert detail["meta"]["prompt_revision"] == 3
            assert detail["meta"]["skill_roots"] is not None
            assert detail["meta"]["agents_files"] is not None
            assert "Always verify before claiming done." in sup.started[-1]["prompt"]
            assert "PA 任务：Prompt audit" in sup.started[-1]["prompt"]
            created_event = next(
                event for event in detail["events"] if event["type"] == "task/created"
            )
            assert created_event["payload"]["prompt_revision"] == 3
            audit_target = next(
                a for a in audits if a.action == "prompt_version"
            )
            assert audit_target.target.startswith("default@v")

    _with_db(monkeypatch, run)


def test_pa_context_refs_chunk_attachment_url_permissions_budget_and_paging(monkeypatch, tmp_path):
    async def run(factory):
        seed = await _seed(factory, tmp_path)
        async with factory() as db:
            user = await db.get(User, seed.user.id)
            other = await db.get(User, seed.other.id)
            resolver = ContextResolver(db)
            refs = [
                {"type": "doc", "document_id": str(seed.doc.id)},
                {"type": "chunk", "document_id": str(seed.doc.id), "chunk_id": seed.c1.id},
                {
                    "type": "attachment",
                    "name": "notes.txt",
                    "text": "ATTACHMENT_MARKER\n" + ("x" * 120),
                    "mime_type": "text/plain",
                },
                {
                    "type": "url",
                    "url": "https://example.com/article",
                    "title": "Example",
                    "text": "URL_EXCERPT_MARKER",
                },
            ]
            resolved = await resolver.resolve(user, refs)
            assert len(resolved["refs"]) == 4
            assert all(item["source_hash"] and item["resolved_at"] for item in resolved["refs"])
            blob = resolved["text"]
            assert "chunk one secret context" in blob
            assert "ATTACHMENT_MARKER" in blob
            assert "URL_EXCERPT_MARKER" in blob
            assert "https://example.com/article" in blob

            # 越权使用 chunk / doc 被拒
            with pytest.raises(HTTPException) as denied:
                await resolver.resolve(
                    other,
                    [{"type": "chunk", "document_id": str(seed.doc.id), "chunk_id": seed.c1.id}],
                )
            assert denied.value.status_code == 403
            with pytest.raises(HTTPException) as denied_doc:
                await resolver.resolve(other, [{"type": "doc", "document_id": str(seed.doc.id)}])
            assert denied_doc.value.status_code == 403

            # disabled chunk 不可引用
            with pytest.raises(HTTPException) as disabled:
                await resolver.resolve(
                    user,
                    [{"type": "chunk", "document_id": str(seed.doc.id), "chunk_id": seed.c2.id}],
                )
            assert disabled.value.status_code == 404

            # 危险/不支持 URL 被拒；attachment 缺 text 被拒
            for bad_url in (
                "file:///etc/passwd",
                "http://127.0.0.1/admin",
                "http://localhost:3000",
                "http://169.254.169.254/latest/meta-data",
                "https://user:pass@example.com/x",
            ):
                with pytest.raises(HTTPException) as bad:
                    await resolver.resolve(user, [{"type": "url", "url": bad_url}])
                assert bad.value.status_code == 422
            with pytest.raises(HTTPException) as no_text:
                await resolver.resolve(user, [{"type": "attachment", "name": "empty"}])
            assert no_text.value.status_code == 422

            # 预算截断仍记录 source_hash / resolved_at / truncated
            truncated = await resolver.resolve(
                user,
                [{"type": "attachment", "name": "big", "text": "y" * 500}],
                budget_chars=50,
                per_ref_chars=50,
            )
            assert truncated["truncated"] is True
            assert truncated["refs"][0]["truncated"] is True
            assert "已按上下文预算截断" in truncated["text"]

            # TaskSpec 使用扩展 ContextRef，context 可分页还原
            service = PaTaskService(db)
            long_text = "PAGED-" + "0123456789" * 30
            sup = FakeSupervisor()
            task = await service._create_task(
                user,
                TaskSpecIn(
                    title="Paged context",
                    goal="Read paged context",
                    project_ref={"project_id": str(seed.workspace.id)},
                    context_refs=[
                        {"type": "attachment", "name": "long.txt", "text": long_text},
                        {"type": "chunk", "document_id": str(seed.doc.id), "chunk_id": seed.c1.id},
                    ],
                ),
                start=True,
                supervisor=sup,
            )
            detail = await service.get_task(user, str(task.id))
            assert [ref["type"] for ref in detail["context_refs"]] == ["attachment", "chunk"]
            loaded = await db.get(type(task), task.id)
            page1 = await service.context_read(loaded, {"offset": 0, "limit": 80})
            page2 = await service.context_read(loaded, {"offset": 80, "limit": 20000})
            assert page1["has_more"] is True
            assert page2["has_more"] is False
            combined = page1["text"] + page2["text"]
            assert "PAGED-0123456789" in combined
            assert "chunk one secret context" in combined
            assert page1["refs"][0]["source_hash"]

    _with_db(monkeypatch, run)
