"""M3: 文件/Git 面板、原生命令/用量、ContextResolver/KB 工具、显式 KB 导入、资产与记忆边界。"""

from __future__ import annotations

import asyncio
import hashlib
import os
import subprocess
import uuid
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.build import controller as build_controller
from src.build import files, kb_import, lock
from src.build.context import ContextResolver, kb_list, kb_search, list_ref_candidates
from src.build.dsh import DshRuntime, EngineSupervisor, _assistant_payload
from src.build.preset_guard import guarded_preset_block
from src.build.service import BuildService
from src.config import postgre_addr
from src.models import (
    Artifact,
    Base,
    BuildEvent,
    BuildSession,
    BuildWorkspace,
    Collection,
    Database,
    Document,
    DocumentChunk,
    PersonalLedger,
    PluginAudit,
    Role,
    Tenant,
    User,
    UserDatabasePermission,
)


def _with_db(monkeypatch, callback):
    schema = f"test_build_m3_{uuid.uuid4().hex[:8]}"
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


async def _noop_record(**kwargs):
    return None


def _git(repo: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "M3 Test",
        "GIT_AUTHOR_EMAIL": "m3@example.com",
        "GIT_COMMITTER_NAME": "M3 Test",
        "GIT_COMMITTER_EMAIL": "m3@example.com",
        "GIT_CONFIG_NOSYSTEM": "1",
    }
    out = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )
    return out.stdout.strip()


def _workspace_for(path: Path):
    return SimpleNamespace(root_path=str(path), path=str(path))


def test_files_tree_content_git_diff_commit_and_escape(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "M3 Test")
    _git(repo, "config", "user.email", "m3@example.com")
    (repo / "README.md").write_text("hello\n", encoding="utf-8")
    (repo / "src").mkdir()
    (repo / "src" / "app.py").write_text("print('ok')\n", encoding="utf-8")
    (repo / "binary.bin").write_bytes(b"\x00\x01\x02")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "initial")
    outside = tmp_path / "outside.txt"
    outside.write_text("secret\n", encoding="utf-8")
    os.symlink(outside, repo / "link.txt")

    workspace = _workspace_for(repo)
    tree = files.read_tree(workspace)
    flat = {child["path"]: child for child in files.read_tree(workspace)["children"]}
    assert "README.md" in flat and "src" in flat
    assert "link.txt" not in flat
    assert tree["truncated"] is False

    content = files.read_content(workspace, "README.md")
    assert content["binary"] is False and content["content"] == "hello\n"
    binary = files.read_content(workspace, "binary.bin")
    assert binary["binary"] is True and binary["content"] is None

    (repo / "README.md").write_text("hello changed\n", encoding="utf-8")
    (repo / "new.txt").write_text("new file\n", encoding="utf-8")
    diff = files.file_diff(workspace, "README.md")
    assert "+hello changed" in diff["diff"]
    new_diff = files.file_diff(workspace, "new.txt")
    assert new_diff["untracked"] is True and "+new file" in new_diff["diff"]
    status = files.git_status(workspace)
    assert status["is_repo"] is True
    assert status["branch"] == "main"
    paths = {item["path"] for item in status["files"]}
    assert {"README.md", "new.txt"} <= paths
    assert status["dirty"] is True and len(status["log"]) == 1
    assert status["log"][0]["subject"] == "initial"

    with pytest.raises(files.WorkspaceError) as exc:
        files.git_commit(workspace, "no confirm", confirm=False)
    assert exc.value.status_code == 422
    committed = files.git_commit(workspace, "feat: m3 commit", confirm=True)
    assert committed["ok"] is True and committed["commit"]
    status_after = files.git_status(workspace)
    assert status_after["dirty"] is False
    assert status_after["log"][0]["subject"] == "feat: m3 commit"
    assert files.git_diff(workspace)["diff"] == ""

    for bad in ("../outside.txt", "/etc/passwd", "link.txt"):
        with pytest.raises(files.WorkspaceError) as bad_exc:
            files.read_content(workspace, bad)
        assert bad_exc.value.status_code == 422
    with pytest.raises(files.WorkspaceError):
        files.resolve_workspace_file(workspace, "link.txt")
    with pytest.raises(files.WorkspaceError):
        files.read_tree(workspace, "link.txt")

    non_repo = tmp_path / "plain"
    non_repo.mkdir()
    assert files.git_status(_workspace_for(non_repo))["is_repo"] is False
    with pytest.raises(files.WorkspaceError) as non_git:
        files.file_diff(_workspace_for(non_repo))
    assert non_git.value.status_code == 409


def test_reveal_workspace_file_in_finder(monkeypatch, tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    target = root / "note.md"
    target.write_text("hello\n", encoding="utf-8")
    outside = tmp_path / "secret.txt"
    outside.write_text("secret\n", encoding="utf-8")
    os.symlink(outside, root / "link.txt")
    workspace = _workspace_for(root)
    calls: list[tuple[list[str], dict]] = []

    def fake_run(argv, **kwargs):
        calls.append((argv, kwargs))
        return SimpleNamespace(returncode=0, stderr="", stdout="")

    monkeypatch.setattr(files.sys, "platform", "darwin")
    monkeypatch.setattr(
        files.shutil, "which", lambda cmd: "/usr/bin/open" if cmd == "open" else None
    )
    monkeypatch.setattr(files.subprocess, "run", fake_run)
    assert files.reveal_in_finder(workspace, "note.md") == {"ok": True, "path": "note.md"}
    assert calls[0][0] == ["open", "-R", str(target)]
    assert calls[0][1]["timeout"] == 5

    monkeypatch.setattr(
        files.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(
            returncode=1, stderr="Finder unavailable", stdout=""
        ),
    )
    with pytest.raises(files.WorkspaceError) as failed:
        files.reveal_in_finder(workspace, "note.md")
    assert failed.value.status_code == 502
    assert "Finder unavailable" in failed.value.detail

    for bad in ("../secret.txt", "link.txt", "missing.md"):
        with pytest.raises(files.WorkspaceError):
            files.reveal_in_finder(workspace, bad)

    monkeypatch.setattr(files.sys, "platform", "linux")
    with pytest.raises(files.WorkspaceError) as unsupported:
        files.reveal_in_finder(workspace, "note.md")
    assert unsupported.value.status_code == 501


def test_files_tree_skips_env_dirs_and_system_files(tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    (root / "report.md").write_text("ok\n", encoding="utf-8")
    (root / ".venv-celery").mkdir()
    (root / ".venv-celery" / "pyvenv.cfg").write_text("home = /usr/bin\n", encoding="utf-8")
    (root / ".venv_old").mkdir()
    (root / ".DS_Store").write_bytes(b"\x00\x00")
    (root / "raw").mkdir()
    (root / "raw" / "events.json").write_text("[]\n", encoding="utf-8")

    tree = files.read_tree(_workspace_for(root))
    top = {child["path"] for child in tree["children"]}
    assert top == {"report.md", "raw"}
    raw = next(child for child in tree["children"] if child["path"] == "raw")
    assert [child["path"] for child in raw["children"]] == ["raw/events.json"]


def test_read_raw_serves_previewable_bytes_and_rejects_others(tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    png = root / "chart.png"
    png_bytes = b"\x89PNG\r\n\x1a\n" + b"0" * 32
    png.write_bytes(png_bytes)
    pdf = root / "report.pdf"
    pdf.write_bytes(b"%PDF-1.4\n")
    (root / "data.bin").write_bytes(b"\x00\x01")
    outside = tmp_path / "secret.png"
    outside.write_bytes(b"secret")
    os.symlink(outside, root / "link.png")
    workspace = _workspace_for(root)

    payload = files.read_raw(workspace, "chart.png")
    assert payload["media_type"] == "image/png"
    assert payload["content"] == png_bytes
    assert payload["size"] == len(png_bytes)
    assert files.read_raw(workspace, "report.pdf")["media_type"] == "application/pdf"

    for bad, code in (
        ("data.bin", 415),
        ("link.png", 422),
        ("../secret.png", 422),
        ("missing.png", 404),
    ):
        with pytest.raises(files.WorkspaceError) as exc:
            files.read_raw(workspace, bad)
        assert exc.value.status_code == code

    # 超过上限时拒绝，不把大文件整块读进内存响应
    original_limit = files.MAX_RAW_BYTES
    files.MAX_RAW_BYTES = 4
    try:
        with pytest.raises(files.WorkspaceError) as too_big:
            files.read_raw(workspace, "chart.png")
        assert too_big.value.status_code == 413
    finally:
        files.MAX_RAW_BYTES = original_limit


def test_reveal_workspace_directory_and_root_in_finder(monkeypatch, tmp_path):
    root = tmp_path / "proj"
    (root / "reports").mkdir(parents=True)
    (root / "note.md").write_text("hello\n", encoding="utf-8")
    workspace = _workspace_for(root)
    calls: list[list[str]] = []

    def fake_run(argv, **kwargs):
        calls.append(list(argv))
        return SimpleNamespace(returncode=0, stderr="", stdout="")

    monkeypatch.setattr(files.sys, "platform", "darwin")
    monkeypatch.setattr(files.shutil, "which", lambda cmd: "/usr/bin/open" if cmd == "open" else None)
    monkeypatch.setattr(files.subprocess, "run", fake_run)

    assert files.reveal_in_finder(workspace) == {"ok": True, "path": ""}
    assert files.reveal_in_finder(workspace, "reports") == {"ok": True, "path": "reports"}
    assert files.reveal_in_finder(workspace, "note.md") == {"ok": True, "path": "note.md"}
    assert calls == [
        ["open", str(root)],
        ["open", str(root / "reports")],
        ["open", "-R", str(root / "note.md")],
    ]
    assert calls[0][0] == "open"

    with pytest.raises(files.WorkspaceError):
        files.reveal_in_finder(workspace, "missing-dir")


def test_reveal_artifact_route_checks_owner_and_delegates(monkeypatch, tmp_path):
    async def run(factory):
        seed = await _seed_kb(factory, tmp_path)
        async with factory() as db:
            user = await db.get(User, seed.user.id)
            other = await db.get(User, seed.other.id)
            opened: list[tuple[str, str]] = []

            def fake_reveal(workspace, relative):
                opened.append((str(workspace.id), relative))
                return {"ok": True, "path": relative}

            monkeypatch.setattr(build_controller.files, "reveal_in_finder", fake_reveal)
            result = await build_controller.build_artifact_reveal(
                str(seed.session.id),
                str(seed.artifact.id),
                user=user,
                service=BuildService(db),
                relation_db=db,
            )
            assert result == {"ok": True, "path": "note.md"}
            assert opened == [(str(seed.workspace.id), "note.md")]

            with pytest.raises(HTTPException) as denied:
                await build_controller.build_artifact_reveal(
                    str(seed.session.id),
                    str(seed.artifact.id),
                    user=other,
                    service=BuildService(db),
                    relation_db=db,
                )
            assert denied.value.status_code == 404

            with pytest.raises(HTTPException) as invalid:
                await build_controller.build_artifact_reveal(
                    str(seed.session.id),
                    "not-a-uuid",
                    user=user,
                    service=BuildService(db),
                    relation_db=db,
                )
            assert invalid.value.status_code == 404

    _with_db(monkeypatch, run)


def test_dsh_query_command_usage_and_supervisor_command(monkeypatch, tmp_path):
    calls: list[tuple[str, dict | None]] = []

    async def fake_request(self, method, params=None, timeout=None):
        calls.append((method, params))
        return {"kind": "command", "execution": {"result": {"kind": "success", "text": "ok"}}}

    runtime = object.__new__(DshRuntime)
    monkeypatch.setattr(runtime, "request", fake_request.__get__(runtime, DshRuntime))
    result = asyncio.run(runtime.query("sid-1", "/compact"))
    assert result["kind"] == "command"
    assert calls == [
        (
            "session/query",
            {
                "sessionId": "sid-1",
                "contentBlocks": [{"type": "text", "text": "/compact"}],
            },
        )
    ]

    payload = _assistant_payload(
        {
            "message": {
                "content": [{"type": "text", "text": "hi"}],
                "source": {"provider": "ametrine", "model": "model-a"},
            },
            "usage": {"inputTokens": 123, "outputTokens": 4},
        }
    )
    assert payload["usage"]["inputTokens"] == 123
    assert payload["model"] == "model-a" and payload["provider"] == "ametrine"
    assert payload["text"] == "hi"

    # Build 默认不注入个人 brief/账本；只有显式 context_text 才进入模型提示。
    assert EngineSupervisor._compose_prompt("hi", []) == ("hi", [])
    composed, _images = EngineSupervisor._compose_prompt(
        "hi", [], context_text="[引用 1] 显式资料"
    )
    assert "显式资料" in composed and composed.startswith("hi")

    supervisor = EngineSupervisor()
    started: list[tuple[str, str]] = []

    async def fake_start(user, session_id, prompt, attachments=None, *, mode="queue", **kwargs):
        started.append((prompt, mode))
        return {"run_id": "run-1", "session_id": session_id}

    monkeypatch.setattr(supervisor, "start_turn", fake_start)
    user = SimpleNamespace(id=1, tenant_id=1)
    res = asyncio.run(supervisor.run_command(user, "sid-1", "/compact"))
    assert res["command"] is True and res["run_id"] == "run-1"
    assert started == [("/compact", "command")]
    with pytest.raises(ValueError):
        asyncio.run(supervisor.run_command(user, "sid-1", "/unknown"))
    with pytest.raises(ValueError):
        asyncio.run(supervisor.run_command(user, "sid-1", "/compact extra"))

    # 已有 runtime 时，command 走 query 而不是 prompt（不 mock 整个 supervisor）
    supervisor2 = EngineSupervisor()
    sid = "66666666-6666-6666-6666-666666666666"
    run_calls: list[str] = []
    workspace = tmp_path / "proj"
    workspace.mkdir()
    monkeypatch.setattr(lock, "project_roots", lambda: [tmp_path.resolve()])
    monkeypatch.setattr(lock, "sync_user_instructions", lambda uid: None)

    class _Db:
        async def get(self, model, key):
            if model is BuildWorkspace:
                return SimpleNamespace(
                    path=str(workspace),
                    root_path=str(workspace),
                    capabilities={},
                )
            return None

    class _Ctx:
        async def __aenter__(self):
            return _Db()

        async def __aexit__(self, *args):
            return False

    class _Service:
        def __init__(self, db):
            self.db = db

        async def get_session(self, user, session_id):
            return SimpleNamespace(
                id=sid, workspace_id="ws-1", kind="build", model="", meta={}
            )

        async def reserve_run(self, user, session, prompt):
            return SimpleNamespace(id=uuid.uuid4())

        async def begin_run(self, *args, **kwargs):
            raise AssertionError("command 不应走 begin_run")

        async def append_event(self, session_id, run_id, event_type, payload):
            run_calls.append(event_type)
            return None

        async def finish_run(self, *args, **kwargs):
            return None

        async def cancel_interactions(self, *args, **kwargs):
            return None

    class _Runtime:
        def __init__(self):
            self.proc = SimpleNamespace(returncode=None)
            self.prompted = False
            self.queried: list[str] = []

        async def prompt(self, *args, **kwargs):
            self.prompted = True

        async def query(self, sid_arg, text):
            self.queried.append((sid_arg, text))

        async def kill(self):
            return None

        async def close(self):
            return None

    from src.build import dsh as dsh_module

    monkeypatch.setattr(dsh_module, "async_session", lambda: _Ctx())
    monkeypatch.setattr(dsh_module, "BuildService", _Service)
    fake_rt = _Runtime()
    from src.build.dsh import RuntimeEntry

    supervisor2._entries[sid] = RuntimeEntry(
        session_id=sid,
        user_id=1,
        tenant_id=1,
        workspace=workspace,
        workspace_id="ws-1",
        profile="ametrine-build",
        kind="build",
        runtime=fake_rt,  # type: ignore[arg-type]
    )
    monitored: list[str] = []

    async def fake_monitor(entry):
        monitored.append(entry.session_id)

    monkeypatch.setattr(supervisor2, "_monitor_turn", fake_monitor)

    async def run_command():
        result = await supervisor2.run_command(user, sid, "/plan")
        entry = supervisor2._entries[sid]
        if entry.monitor_task is not None:
            await entry.monitor_task
        return result

    cmd_result = asyncio.run(run_command())
    assert cmd_result["command"] is True
    assert fake_rt.prompted is False
    assert fake_rt.queried == [(sid, "/plan")]
    assert "ametrine/command" in run_calls
    assert monitored == [sid]


async def _seed_kb(factory, tmp_path: Path, *, grant_write: bool = False):
    async with factory() as db:
        db.add(Role(id=1, name="user"))
        await db.flush()
        user = User(
            name=f"u-{uuid.uuid4().hex[:6]}",
            password="x",
            role_id=1,
            is_active=True,
            token_version=0,
        )
        other = User(
            name=f"u-{uuid.uuid4().hex[:6]}",
            password="x",
            role_id=1,
            is_active=True,
            token_version=0,
        )
        db.add_all([user, other])
        await db.flush()
        database = Database(name=f"kb-{uuid.uuid4().hex[:6]}", description="M3 KB")
        db.add(database)
        await db.flush()
        collection = Collection(name=f"col-{uuid.uuid4().hex[:6]}", database_id=database.id)
        db.add(collection)
        await db.flush()
        doc = Document(
            id=uuid.uuid4(),
            title="guide.md",
            uploader=user.name,
            collection_id=collection.id,
            meta={"sha256": "abc"},
        )
        db.add(doc)
        await db.flush()
        db.add(
            DocumentChunk(
                doc_id=doc.id,
                content="Ametrine Build context resolver snippet",
                enabled=True,
            )
        )
        db.add(
            UserDatabasePermission(
                user_id=user.id,
                database_id=database.id,
                can_read=True,
                can_write=grant_write,
                can_manage=False,
            )
        )
        workspace = BuildWorkspace(
            user_id=user.id,
            name="Repo",
            path=str(tmp_path),
            root_path=str(tmp_path),
            slug=f"repo-{uuid.uuid4().hex[:6]}",
            capabilities={},
            meta={"managed": True},
        )
        db.add(workspace)
        await db.flush()
        session = BuildSession(
            workspace_id=workspace.id,
            user_id=user.id,
            title="M3 session",
            meta={},
        )
        db.add(session)
        await db.flush()
        db.add(
            BuildEvent(
                session_id=session.id,
                seq=1,
                type="assistant/message",
                payload={"data": {"text": "previous answer from session"}},
            )
        )
        (tmp_path / "note.md").write_text("artifact content for context", encoding="utf-8")
        artifact = Artifact(
            session_id=session.id,
            workspace_id=workspace.id,
            user_id=user.id,
            path="note.md",
            title="note.md",
            kind="file",
            size=len(b"artifact content for context"),
            sha256=hashlib.sha256(b"artifact content for context").hexdigest(),
        )
        db.add(artifact)
        await db.commit()
        await db.refresh(user)
        await db.refresh(other)
        await db.refresh(database)
        await db.refresh(collection)
        await db.refresh(doc)
        await db.refresh(workspace)
        await db.refresh(session)
        await db.refresh(artifact)
        return SimpleNamespace(
            user=user,
            other=other,
            database=database,
            collection=collection,
            doc=doc,
            workspace=workspace,
            session=session,
            artifact=artifact,
        )


def test_context_resolver_refs_permissions_budget_and_personal_quote(monkeypatch, tmp_path):
    monkeypatch.setattr(kb_import, "doc_addr", str(tmp_path / "stored"))

    async def run(factory):
        seed = await _seed_kb(factory, tmp_path)
        async with factory() as db:
            user = await db.get(User, seed.user.id)
            other = await db.get(User, seed.other.id)
            resolver = ContextResolver(db)
            refs = [
                {"type": "kb_database", "name": seed.database.name},
                {"type": "kb_collection", "database_name": seed.database.name, "collection_name": seed.collection.name},
                {"type": "kb_document", "document_id": str(seed.doc.id)},
                {"type": "build_session", "session_id": str(seed.session.id)},
                {"type": "build_artifact", "artifact_id": str(seed.artifact.id)},
            ]
            resolved = await resolver.resolve(user, refs)
            assert len(resolved["refs"]) == 5
            assert all(item["source_hash"] for item in resolved["refs"])
            text_blob = resolved["text"]
            assert seed.database.name in text_blob
            assert "Ametrine Build context resolver snippet" in text_blob
            assert "previous answer from session" in text_blob
            assert "artifact content for context" in text_blob

            # 权限：没有授权的用户不能读 KB 库/集合/文档，也不能引用别人的会话/产物
            with pytest.raises(HTTPException) as denied:
                await resolver.resolve(other, [refs[0]])
            assert denied.value.status_code == 403
            with pytest.raises(HTTPException) as denied_doc:
                await resolver.resolve(other, [refs[2]])
            assert denied_doc.value.status_code == 403
            with pytest.raises(HTTPException) as denied_session:
                await resolver.resolve(other, [refs[3]])
            assert denied_session.value.status_code == 403
            with pytest.raises(HTTPException) as denied_artifact:
                await resolver.resolve(other, [refs[4]])
            assert denied_artifact.value.status_code == 403

            # 预算截断与来源可解释
            truncated = await resolver.resolve(
                user,
                [{"type": "build_artifact", "artifact_id": str(seed.artifact.id)}],
                budget_chars=10,
                per_ref_chars=10,
            )
            assert truncated["truncated"] is True
            assert truncated["refs"][0]["truncated"] is True
            assert truncated["refs"][0]["resolved_at"]

            # 越界/伪造引用类型被拒
            with pytest.raises(HTTPException) as bad:
                await resolver.resolve(user, [{"type": "unknown"}])
            assert bad.value.status_code == 422

            # personal_quote：只有当前租户自己的账本原话可引用
            tenant = Tenant(name=f"t-{uuid.uuid4().hex[:6]}", mode="personal")
            db.add(tenant)
            await db.flush()
            now = datetime.now(timezone.utc)
            ledger_id = f"ev-{uuid.uuid4().hex[:12]}"
            stamp = now.isoformat()
            payload = {
                "v": 1, "seq": 1, "id": ledger_id,
                "occurred_at": stamp, "recorded_at": stamp,
                "actor": "哥哥", "source": "live", "kind": "ask",
                "text": "personal quote text", "valid_from": stamp,
                "valid_until": None, "provenance": {},
                "prev": "0" * 64, "hash": "h" * 64,
            }
            db.add(
                PersonalLedger(
                    tenant_id=tenant.id,
                    seq=1,
                    id=ledger_id,
                    prev="0" * 64,
                    hash="h" * 64,
                    occurred_at=now,
                    recorded_at=now,
                    actor="哥哥",
                    source="live",
                    kind="ask",
                    text="personal quote text",
                    valid_from=now,
                    payload=payload,
                )
            )
            user.personal_tenant_id = tenant.id
            await db.commit()
            await db.refresh(user)
            quote = await resolver.resolve(
                user, [{"type": "personal_quote", "event_id": ledger_id}]
            )
            assert "personal quote text" in quote["text"]
            assert quote["refs"][0]["source_hash"] == "h" * 64
            with pytest.raises(HTTPException) as missing:
                await resolver.resolve(user, [{"type": "personal_quote", "event_id": "ev-nope"}])
            assert missing.value.status_code == 404

            # 记忆门边界：被撤回的原话即使知道 event_id 也不能经解析器带入上下文
            retract_stamp = stamp
            retract_payload = {
                "v": 1, "seq": 2, "id": f"ev-{uuid.uuid4().hex[:12]}",
                "occurred_at": retract_stamp, "recorded_at": retract_stamp,
                "actor": "amy", "source": "live", "kind": "retract",
                "text": f"[retract] {ledger_id}", "valid_from": retract_stamp,
                "valid_until": None,
                "provenance": {"retract_of": ledger_id, "reason": "test"},
                "prev": "h" * 64, "hash": "r" * 64,
            }
            db.add(
                PersonalLedger(
                    tenant_id=tenant.id,
                    seq=2,
                    id=retract_payload["id"],
                    prev="h" * 64,
                    hash="r" * 64,
                    occurred_at=now,
                    recorded_at=now,
                    actor="amy",
                    source="live",
                    kind="retract",
                    text=retract_payload["text"],
                    valid_from=now,
                    payload=retract_payload,
                )
            )
            await db.commit()
            with pytest.raises(HTTPException) as barred:
                await resolver.resolve(
                    user, [{"type": "personal_quote", "event_id": ledger_id}]
                )
            assert barred.value.status_code == 403

            # 引用候选只列可读 KB
            candidates = await list_ref_candidates(
                db, user, workspace_id=str(seed.workspace.id), q=""
            )
            assert [item["name"] for item in candidates["databases"]] == [seed.database.name]
            assert candidates["artifacts"][0]["path"] == "note.md"
            other_candidates = await list_ref_candidates(db, other, workspace_id=str(seed.workspace.id))
            assert other_candidates["databases"] == []
            assert other_candidates["artifacts"] == []

            # prompt 事件持久化 context_refs，刷新详情仍可见
            session_row = await db.get(BuildSession, seed.session.id)
            service = BuildService(db)
            await service.begin_run(
                user,
                session_row,
                "use kb",
                None,
                context_refs=[
                    {
                        "type": "kb_database",
                        "name": seed.database.name,
                        "label": seed.database.name,
                        "source_hash": "a" * 64,
                    }
                ],
            )
            detail = await service.detail(user, str(seed.session.id))
            prompt_events = [
                event for event in detail["events"] if event["type"] == "ametrine/prompt"
            ]
            assert prompt_events
            assert prompt_events[-1]["data"]["context_refs"][0]["name"] == seed.database.name
            assert prompt_events[-1]["data"]["context_refs"][0]["source_hash"] == "a" * 64

    _with_db(monkeypatch, run)


def test_dsh_command_notifications_store_usage_and_compaction(monkeypatch, tmp_path):
    async def run(factory):
        async with factory() as db:
            db.add(Role(id=1, name="user"))
            await db.flush()
            user = User(
                name=f"u-{uuid.uuid4().hex[:6]}",
                password="x",
                role_id=1,
                is_active=True,
                token_version=0,
            )
            db.add(user)
            await db.flush()
            workspace = BuildWorkspace(
                user_id=user.id,
                name="Repo",
                path=str(tmp_path),
                root_path=str(tmp_path),
                slug=f"repo-{uuid.uuid4().hex[:6]}",
                capabilities={},
                meta={},
            )
            db.add(workspace)
            await db.flush()
            session = BuildSession(
                workspace_id=workspace.id, user_id=user.id, title="notify", meta={}
            )
            db.add(session)
            await db.commit()
            await db.refresh(session)
            sid = str(session.id)

        from src.build import dsh as dsh_module
        from src.build.dsh import RuntimeEntry

        class _Ctx:
            def __init__(self):
                self.session = factory()

            async def __aenter__(self):
                return await self.session.__aenter__()

            async def __aexit__(self, *args):
                return await self.session.__aexit__(*args)

        monkeypatch.setattr(dsh_module, "async_session", lambda: _Ctx())
        supervisor = EngineSupervisor()
        supervisor._entries[sid] = RuntimeEntry(
            session_id=sid,
            user_id=user.id,
            tenant_id=None,
            workspace=tmp_path,
            workspace_id=str(workspace.id),
            profile="ametrine-build",
            kind="build",
            runtime=SimpleNamespace(proc=None),  # type: ignore[arg-type]
            run_id=None,
        )
        await supervisor._handle_notification(
            sid,
            {
                "method": "session.event",
                "params": {
                    "sessionId": sid,
                    "event": {
                        "type": "assistant/message",
                        "data": {
                            "message": {
                                "content": [{"type": "text", "text": "done"}],
                                "source": {"provider": "ametrine", "model": "m3"},
                            },
                            "usage": {"inputTokens": 900, "outputTokens": 10},
                        },
                    },
                },
            },
        )
        await supervisor._handle_notification(
            sid,
            {
                "method": "session.event",
                "params": {
                    "sessionId": sid,
                    "event": {
                        "type": "compaction/summary",
                        "data": {
                            "compactionId": "c1",
                            "shadowedTokenCount": 400,
                            "summary": "should-not-be-stored",
                            "rawOutput": "secret",
                        },
                    },
                },
            },
        )
        async with factory() as db:
            rows = (
                await db.execute(
                    select(BuildEvent)
                    .where(BuildEvent.session_id == session.id)
                    .order_by(BuildEvent.seq)
                )
            ).scalars().all()
            assert [row.type for row in rows] == ["assistant/message", "compaction/summary"]
            assert rows[0].payload["data"]["usage"]["inputTokens"] == 900
            assert rows[0].payload["data"]["model"] == "m3"
            compaction = rows[1].payload["data"]
            assert compaction["shadowedTokenCount"] == 400
            assert "summary" not in compaction and "rawOutput" not in compaction

    _with_db(monkeypatch, run)


def test_kb_list_and_search_permissions_and_sources(monkeypatch, tmp_path):
    async def run(factory):
        seed = await _seed_kb(factory, tmp_path)
        async with factory() as db:
            user = await db.get(User, seed.user.id)
            other = await db.get(User, seed.other.id)

            listing = await kb_list(db, user, database_name=seed.database.name)
            assert listing["collections"] == [seed.collection.name]
            assert listing["documents"][0]["title"] == "guide.md"
            with pytest.raises(HTTPException) as denied_list:
                await kb_list(db, other, database_name=seed.database.name)
            assert denied_list.value.status_code == 403

            hits = await kb_search(
                db,
                user,
                database_name=seed.database.name,
                collection_name=seed.collection.name,
                query="Ametrine",
            )
            assert len(hits["results"]) == 1
            result = hits["results"][0]
            assert result["title"] == "guide.md"
            assert result["doc_id"] == str(seed.doc.id)
            assert "context resolver snippet" in result["text"]

            with pytest.raises(HTTPException) as denied_search:
                await kb_search(
                    db,
                    other,
                    database_name=seed.database.name,
                    collection_name=seed.collection.name,
                    query="Ametrine",
                )
            assert denied_search.value.status_code == 403

            # 用真实 chunk id 走 vector hit 路径
            chunk = (
                await db.execute(
                    select(DocumentChunk).where(DocumentChunk.doc_id == seed.doc.id)
                )
            ).scalar_one()

            class FakeVector2:
                async def document_query_service(self, **kwargs):
                    return [{"doc_id": str(seed.doc.id), "chunk_id": chunk.id, "distance": 0.12}]

            vector_hits = await kb_search(
                db,
                user,
                database_name=seed.database.name,
                collection_name=seed.collection.name,
                query="snippet",
                vector_document_service=FakeVector2(),
            )
            assert vector_hits["results"][0]["text"].startswith("Ametrine Build")
            assert vector_hits["results"][0]["score"] == 0.12

    _with_db(monkeypatch, run)


def test_explicit_kb_import_confirm_permission_dedupe_audit(monkeypatch, tmp_path):
    doc_dir = tmp_path / "stored"
    monkeypatch.setattr(kb_import, "doc_addr", str(doc_dir))
    monkeypatch.setattr(
        kb_import.inference_bindings, "embedding_identity", lambda: "bge-m3:test"
    )

    async def run(factory):
        seed = await _seed_kb(factory, tmp_path, grant_write=True)
        async with factory() as db:
            user = await db.get(User, seed.user.id)
            other = await db.get(User, seed.other.id)
            artifact = await db.get(Artifact, seed.artifact.id)
            workspace = await db.get(BuildWorkspace, seed.workspace.id)
            assert artifact is not None and workspace is not None

            class FakeEmbedding:
                def embed_documents(self, texts):
                    return [[0.1, 0.2] for _ in texts]

            def fake_chunker(path):
                return (
                    [SimpleNamespace(page_content="imported chunk", metadata={"source": path})],
                    [[0.1, 0.2]],
                )

            class FakeMilvus:
                def __init__(self):
                    self.used: list[str] = []
                    self.inserted: list[dict] = []

                def use_database(self, db_name):
                    self.used.append(db_name)

                def describe_collection(self, collection_name):
                    assert collection_name == seed.collection.name
                    return {
                        "fields": [
                            {"name": "embedding"},
                            {"name": "doc_id"},
                            {"name": "chunk_id"},
                            {"name": "source_type"},
                            {"name": "embedding_model"},
                            {"name": "created_at"},
                        ]
                    }

                def insert(self, collection_name, data):
                    assert collection_name == seed.collection.name
                    self.inserted.extend(data)

            milvus = FakeMilvus()
            with pytest.raises(HTTPException) as no_confirm:
                await kb_import.import_artifact_to_kb(
                    db,
                    user,
                    artifact=artifact,
                    workspace=workspace,
                    database_name=seed.database.name,
                    collection_name=seed.collection.name,
                    confirm=False,
                    embedding_model=FakeEmbedding(),
                    milvus=milvus,
                    chunker=fake_chunker,
                )
            assert no_confirm.value.status_code == 422

            with pytest.raises(HTTPException) as no_write:
                await kb_import.import_artifact_to_kb(
                    db,
                    other,
                    artifact=artifact,
                    workspace=workspace,
                    database_name=seed.database.name,
                    collection_name=seed.collection.name,
                    confirm=True,
                    embedding_model=FakeEmbedding(),
                    milvus=milvus,
                    chunker=fake_chunker,
                )
            assert no_write.value.status_code == 403

            imported = await kb_import.import_artifact_to_kb(
                db,
                user,
                artifact=artifact,
                workspace=workspace,
                database_name=seed.database.name,
                collection_name=seed.collection.name,
                confirm=True,
                embedding_model=FakeEmbedding(),
                milvus=milvus,
                chunker=fake_chunker,
            )
            assert imported["ok"] is True
            assert imported["chunk_count"] == 1
            assert imported["document_id"]
            assert milvus.used == [seed.database.name]
            assert len(milvus.inserted) == 1
            assert milvus.inserted[0]["doc_id"] == imported["document_id"]
            assert milvus.inserted[0]["source_type"] == "document"
            assert milvus.inserted[0]["embedding_model"] == "bge-m3:test"

            await db.refresh(artifact)
            assert str(artifact.kb_document_id) == imported["document_id"]
            stored_doc = await db.get(Document, uuid.UUID(imported["document_id"]))
            assert stored_doc is not None and stored_doc.meta["sha256"]
            assert stored_doc.meta["index_status"] == "indexed"
            audit = (
                await db.execute(
                    select(PluginAudit).where(PluginAudit.profile == "build-kb-import")
                )
            ).scalars().all()
            assert len(audit) == 1
            assert audit[0].detail["artifact_id"] == str(artifact.id)
            assert audit[0].action == "kb_import" and audit[0].status == "ok"

            # 同集合同内容 sha256 去重
            with pytest.raises(HTTPException) as duplicate:
                await kb_import.import_artifact_to_kb(
                    db,
                    user,
                    artifact=artifact,
                    workspace=workspace,
                    database_name=seed.database.name,
                    collection_name=seed.collection.name,
                    confirm=True,
                    embedding_model=FakeEmbedding(),
                    milvus=milvus,
                    chunker=fake_chunker,
                )
            assert duplicate.value.status_code == 409

            # 仅接受 workspace 内路径：同名符号链接被拒
            outside = tmp_path.parent / f"outside-{uuid.uuid4().hex}.md"
            outside.write_text("outside", encoding="utf-8")
            link_path = tmp_path / "evil-link.md"
            os.symlink(outside, link_path)
            artifact.path = "evil-link.md"
            await db.commit()
            with pytest.raises(HTTPException) as symlink_denied:
                await kb_import.import_artifact_to_kb(
                    db,
                    user,
                    artifact=artifact,
                    workspace=workspace,
                    database_name=seed.database.name,
                    collection_name=seed.collection.name,
                    confirm=True,
                    embedding_model=FakeEmbedding(),
                    milvus=milvus,
                    chunker=fake_chunker,
                )
            assert symlink_denied.value.status_code == 422
            outside.unlink(missing_ok=True)
            link_path.unlink(missing_ok=True)

    _with_db(monkeypatch, run)


def test_explicit_kb_import_cleans_up_when_milvus_unavailable_or_insert_fails(monkeypatch, tmp_path):
    from pymilvus.exceptions import MilvusException

    from src.vector.errors import MilvusServiceUnavailable

    doc_dir = tmp_path / "stored"
    monkeypatch.setattr(kb_import, "doc_addr", str(doc_dir))
    monkeypatch.setattr(
        kb_import.inference_bindings, "embedding_identity", lambda: "bge-m3:test"
    )

    class FakeEmbedding:
        def embed_documents(self, texts):
            return [[0.1, 0.2] for _ in texts]

    def fake_chunker(path):
        return (
            [SimpleNamespace(page_content="imported chunk", metadata={"source": path})],
            [[0.1, 0.2]],
        )

    class UnavailableMilvus:
        def use_database(self, db_name):
            raise MilvusServiceUnavailable("Milvus down")

    class FailingInsertMilvus:
        def use_database(self, db_name):
            self.db = db_name

        def describe_collection(self, collection_name):
            return {"fields": [{"name": "embedding"}, {"name": "doc_id"}, {"name": "chunk_id"}]}

        def insert(self, collection_name, data):
            raise MilvusException(message="insert failed")

    async def run(factory):
        seed = await _seed_kb(factory, tmp_path, grant_write=True)
        async with factory() as db:
            user = await db.get(User, seed.user.id)
            artifact = await db.get(Artifact, seed.artifact.id)
            workspace = await db.get(BuildWorkspace, seed.workspace.id)
            assert artifact is not None and workspace is not None
            before_docs = (await db.execute(select(Document))).scalars().all()
            before_chunks = (await db.execute(select(DocumentChunk))).scalars().all()

            with pytest.raises(HTTPException) as unavailable:
                await kb_import.import_artifact_to_kb(
                    db,
                    user,
                    artifact=artifact,
                    workspace=workspace,
                    database_name=seed.database.name,
                    collection_name=seed.collection.name,
                    confirm=True,
                    embedding_model=FakeEmbedding(),
                    milvus=UnavailableMilvus(),
                    chunker=fake_chunker,
                )
            assert unavailable.value.status_code == 503
            assert "本次导入未写入知识库" in unavailable.value.detail
            assert not doc_dir.exists() or list(doc_dir.iterdir()) == []
            assert len((await db.execute(select(Document))).scalars().all()) == len(before_docs)
            assert len((await db.execute(select(DocumentChunk))).scalars().all()) == len(before_chunks)

            with pytest.raises(HTTPException) as failed:
                await kb_import.import_artifact_to_kb(
                    db,
                    user,
                    artifact=artifact,
                    workspace=workspace,
                    database_name=seed.database.name,
                    collection_name=seed.collection.name,
                    confirm=True,
                    embedding_model=FakeEmbedding(),
                    milvus=FailingInsertMilvus(),
                    chunker=fake_chunker,
                )
            assert failed.value.status_code == 502
            assert "未留下导入记录" in failed.value.detail
            assert list(doc_dir.iterdir()) == []
            after_docs = (await db.execute(select(Document))).scalars().all()
            after_chunks = (await db.execute(select(DocumentChunk))).scalars().all()
            assert len(after_docs) == len(before_docs)
            assert len(after_chunks) == len(before_chunks)
            await db.refresh(artifact)
            assert artifact.kb_document_id is None
            audits = (
                await db.execute(
                    select(PluginAudit).where(PluginAudit.profile == "build-kb-import")
                )
            ).scalars().all()
            assert audits == []

    _with_db(monkeypatch, run)


def test_asset_roots_skill_dirs_overlay_and_agents_sync(monkeypatch, tmp_path):
    skills = tmp_path / "skills"
    local_skill = skills / "local" / "demo-skill"
    local_skill.mkdir(parents=True)
    (local_skill / "SKILL.md").write_text(
        "---\nname: demo-skill\ndescription: M3 fixture skill\n---\n# demo\n",
        encoding="utf-8",
    )
    community_skill = skills / "community" / "other-skill"
    community_skill.mkdir(parents=True)
    (community_skill / "SKILL.md").write_text("# other\n", encoding="utf-8")
    agents = skills / "AGENTS.md"
    agents.write_text("M3_AGENTS_MARKER: follow repo rules", encoding="utf-8")

    monkeypatch.setenv(
        "AMETRINE_BUILD_ASSET_ROOTS",
        os.pathsep.join([str(skills), str(agents)]),
    )
    assert lock.asset_roots() == [skills.resolve()]
    dirs = lock.skill_dirs()
    assert skills.resolve() in dirs
    assert (skills / "local").resolve() in dirs
    assert (skills / "community").resolve() in dirs

    block = guarded_preset_block(
        lock.runtime_dir(), "standard", extra_skill_dirs=lock.skill_dirs()
    )
    assert f'- "{skills.resolve()}"' in block
    assert f'- "{(skills / "local").resolve()}"' in block
    assert "id: tool-plugin-manager" not in block
    assert "id: tool-skill" in block

    monkeypatch.setattr(lock, "home", lambda: tmp_path / "dsh-home")
    target = lock.sync_user_instructions(4242)
    assert target == tmp_path / "dsh-home" / "users" / "u4242" / "AGENTS.md"
    assert "M3_AGENTS_MARKER" in target.read_text(encoding="utf-8")

    # 沙箱 policy 把资产目录列入只读白名单（read roots），不会放开整个 home
    from src.build import runtime_sandbox

    policy = runtime_sandbox.SandboxPolicy.for_user(
        4242,
        tmp_path / "workspace",
        tmp_path / "dsh-home" / "users" / "u4242",
        asset_roots=lock.asset_roots(),
    )
    assert skills.resolve() in policy.asset_roots
