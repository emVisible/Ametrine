"""产物可逆版本：改前快照、回收站恢复、确定性围栏与彻底删除审计。"""

from __future__ import annotations

import asyncio
import hashlib
import os
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.build import artifact_versions, controller as build_controller, files
from src.build import service as build_service_module
from src.build.context import list_ref_candidates
from src.build.service import BuildService
from src.config import postgre_addr
from src.models import (
    Artifact,
    ArtifactVersion,
    Base,
    BuildRun,
    BuildSession,
    BuildWorkspace,
    PluginAudit,
    Role,
    User,
)


def _sha(text_value: str) -> str:
    return hashlib.sha256(text_value.encode("utf-8")).hexdigest()


async def _noop_record(**kwargs):
    return None


def _with_db(monkeypatch, callback):
    monkeypatch.setattr(build_service_module.activity, "record", _noop_record)
    schema = f"test_artifact_versions_{uuid.uuid4().hex[:8]}"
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


async def _seed(factory, tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "out.md").write_text("v1", encoding="utf-8")
    async with factory() as db:
        db.add(Role(id=1, name="user"))
        await db.flush()
        user = User(
            name=f"av-{uuid.uuid4().hex[:6]}",
            password="x",
            role_id=1,
            is_active=True,
            token_version=0,
        )
        other = User(
            name=f"av-other-{uuid.uuid4().hex[:6]}",
            password="x",
            role_id=1,
            is_active=True,
            token_version=0,
        )
        db.add_all([user, other])
        await db.flush()
        workspace = BuildWorkspace(
            user_id=user.id,
            name="Versions Repo",
            path=str(repo),
            root_path=str(repo),
            slug=f"av-{uuid.uuid4().hex[:6]}",
            capabilities={},
            meta={"managed": True},
        )
        db.add(workspace)
        await db.flush()
        session = BuildSession(
            workspace_id=workspace.id,
            user_id=user.id,
            title="Versions session",
            kind="build",
            status="idle",
            meta={},
        )
        db.add(session)
        await db.flush()
        artifact = Artifact(
            session_id=session.id,
            workspace_id=workspace.id,
            user_id=user.id,
            path="out.md",
            title="out.md",
            kind="markdown",
            size=2,
            sha256=_sha("v1"),
        )
        db.add(artifact)
        await db.commit()
        await db.refresh(user)
        await db.refresh(other)
        await db.refresh(workspace)
        await db.refresh(session)
        await db.refresh(artifact)
        return SimpleNamespace(
            repo=repo,
            user=user,
            other=other,
            workspace=workspace,
            session=session,
            artifact=artifact,
        )


def test_restore_workspace_content_is_atomic_and_refuses_symlinks(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    workspace = SimpleNamespace(root_path=str(repo), path=str(repo))
    created = files.restore_workspace_content(workspace, "docs/a.md", b"hello")
    assert created["ok"] is True and created["sha256"] == _sha("hello")
    assert (repo / "docs" / "a.md").read_bytes() == b"hello"
    # 覆盖已有文件同样原子写
    files.restore_workspace_content(workspace, "docs/a.md", b"world")
    assert (repo / "docs" / "a.md").read_bytes() == b"world"

    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"safe")
    os.symlink(outside, repo / "link.md")
    with pytest.raises(files.WorkspaceError) as linked:
        files.restore_workspace_content(workspace, "link.md", b"bad")
    assert linked.value.status_code == 422
    assert outside.read_bytes() == b"safe"
    with pytest.raises(files.WorkspaceError) as escape:
        files.restore_workspace_content(workspace, "../escape.md", b"bad")
    assert escape.value.status_code == 422
    assert not (tmp_path / "escape.md").exists()


def test_artifact_versions_stage_edit_trash_restore_purge_and_cleanup(monkeypatch, tmp_path):
    snapshots = tmp_path / "snapshots"
    monkeypatch.setenv("AMETRINE_BUILD_ARTIFACT_SNAPSHOTS", str(snapshots))

    async def run(factory):
        seed = await _seed(factory, tmp_path)
        repo = seed.repo
        async with factory() as db:
            user = await db.get(User, seed.user.id)
            other = await db.get(User, seed.other.id)
            session = await db.get(BuildSession, seed.session.id)
            artifact = await db.get(Artifact, seed.artifact.id)
            service = BuildService(db)

            # ── run1：edit 改写 → pre_edit 快照（旧内容 v1）──
            run1 = await service.reserve_run(user, session, "edit out.md")
            manifest = (run1.meta or {}).get("pre_artifacts") or []
            assert len(manifest) == 1
            assert manifest[0]["sha256"] == _sha("v1")
            assert (snapshots / manifest[0]["staged"]).exists()
            (repo / "out.md").write_text("v2", encoding="utf-8")
            created = await service.sync_artifacts(session, user, run_id=run1.id)
            assert created == []
            await service.finish_run(run1.id, status="done")
            await db.refresh(artifact)
            assert artifact.sha256 == _sha("v2") and artifact.size == 2
            versions = await service.artifact_versions(
                user, str(session.id), str(artifact.id)
            )
            assert len(versions["versions"]) == 1
            v1 = versions["versions"][0]
            assert v1["reason"] == "pre_edit" and v1["sha256"] == _sha("v1")
            assert v1["size"] == 2 and v1["path"] == "out.md"
            assert not (snapshots / "staging" / str(run1.id)).exists()
            blobs = list((snapshots / "artifacts" / str(artifact.id)).glob("*.blob"))
            assert len(blobs) == 1

            # ── run2：新增 new.md + 未改 out.md → 不产生多余版本 ──
            run2 = await service.reserve_run(user, session, "add new.md")
            (repo / "new.md").write_text("fresh", encoding="utf-8")
            created2 = await service.sync_artifacts(session, user)
            await service.finish_run(run2.id, status="done")
            assert [item["path"] for item in created2] == ["new.md"]
            versions = await service.artifact_versions(
                user, str(session.id), str(artifact.id)
            )
            assert len(versions["versions"]) == 1
            new_art = (
                await db.execute(
                    select(Artifact).where(
                        Artifact.session_id == session.id, Artifact.path == "new.md"
                    )
                )
            ).scalar_one()
            assert not (snapshots / "staging" / str(run2.id)).exists()
            detail = await service.detail(user, str(session.id))
            assert {a["path"] for a in detail["artifacts"]} == {"out.md", "new.md"}
            assert detail["trash"] == []

            # ── run3：删除 out.md → trash + pre_delete 快照（v2）──
            run3 = await service.reserve_run(user, session, "rm out.md")
            (repo / "out.md").unlink()
            await service.sync_artifacts(session, user, run_id=run3.id)
            await service.finish_run(run3.id, status="done")
            await db.refresh(artifact)
            assert artifact.deleted_at is not None
            versions = await service.artifact_versions(
                user, str(session.id), str(artifact.id)
            )
            assert len(versions["versions"]) == 2
            newest = versions["versions"][0]
            assert newest["reason"] == "pre_delete" and newest["sha256"] == _sha("v2")
            detail = await service.detail(user, str(session.id))
            assert [a["path"] for a in detail["artifacts"]] == ["new.md"]
            assert [t["path"] for t in detail["trash"]] == ["out.md"]
            assert detail["trash"][0]["deleted_at"]
            active_only = await service.artifacts(user, str(session.id))
            assert [a["path"] for a in active_only] == ["new.md"]

            # 引用候选不暴露回收站产物
            cands = await list_ref_candidates(
                db, user, workspace_id=str(seed.workspace.id)
            )
            assert [a["path"] for a in cands["artifacts"]] == ["new.md"]

            # 控制器直接入口
            ctl = await build_controller.build_artifact_versions(
                str(session.id), str(artifact.id), user=user, service=service
            )
            assert len(ctl["versions"]) == 2

            # 非所有者不可见
            with pytest.raises(HTTPException) as denied:
                await service.artifact_versions(other, str(session.id), str(artifact.id))
            assert denied.value.status_code == 404

            # ── 恢复回收站产物最新版（v2）；需 confirm ──
            with pytest.raises(HTTPException) as no_confirm:
                await service.restore_artifact(
                    user, str(session.id), str(artifact.id), version_id=None, confirm=False
                )
            assert no_confirm.value.status_code == 422
            restored = await service.restore_artifact(
                user, str(session.id), str(artifact.id), version_id=None, confirm=True
            )
            assert restored["ok"] is True and restored["pre_restore_version_id"] is None
            assert restored["artifact"]["deleted_at"] is None
            assert (repo / "out.md").read_text(encoding="utf-8") == "v2"
            versions = await service.artifact_versions(
                user, str(session.id), str(artifact.id)
            )
            assert len(versions["versions"]) == 2

            # ── 回版到 v1：先存当前 v2 为 pre_restore，再写回 v1 ──
            restored_old = await service.restore_artifact(
                user,
                str(session.id),
                str(artifact.id),
                version_id=v1["id"],
                confirm=True,
            )
            assert restored_old["pre_restore_version_id"]
            assert (repo / "out.md").read_text(encoding="utf-8") == "v1"
            await db.refresh(artifact)
            assert artifact.sha256 == _sha("v1")
            versions = await service.artifact_versions(
                user, str(session.id), str(artifact.id)
            )
            assert len(versions["versions"]) == 3
            assert versions["versions"][0]["reason"] == "pre_restore"
            assert versions["versions"][0]["sha256"] == _sha("v2")

            # 不存在版本 404；无版本产物恢复 409
            with pytest.raises(HTTPException) as no_version:
                await service.restore_artifact(
                    user,
                    str(session.id),
                    str(artifact.id),
                    version_id=str(uuid.uuid4()),
                    confirm=True,
                )
            assert no_version.value.status_code == 404
            with pytest.raises(HTTPException) as no_versions:
                await service.restore_artifact(
                    user, str(session.id), str(new_art.id), version_id=None, confirm=True
                )
            assert no_versions.value.status_code == 409

            # ── 彻底删除：仅回收站 + confirm + 清文件 + 审计 ──
            with pytest.raises(HTTPException) as active_purge:
                await service.purge_artifact(
                    user, str(session.id), str(new_art.id), confirm=True
                )
            assert active_purge.value.status_code == 409

            run4 = await service.reserve_run(user, session, "rm new.md")
            (repo / "new.md").unlink()
            await service.sync_artifacts(session, user, run_id=run4.id)
            await service.finish_run(run4.id, status="done")
            new_versions = await service.artifact_versions(
                user, str(session.id), str(new_art.id)
            )
            assert len(new_versions["versions"]) == 1
            with pytest.raises(HTTPException) as purge_no_confirm:
                await service.purge_artifact(
                    user, str(session.id), str(new_art.id), confirm=False
                )
            assert purge_no_confirm.value.status_code == 422
            purged = await service.purge_artifact(
                user, str(session.id), str(new_art.id), confirm=True
            )
            assert purged == {
                "ok": True,
                "artifact_id": str(new_art.id),
                "deleted_versions": 1,
            }
            assert await db.get(Artifact, new_art.id) is None
            assert not (snapshots / "artifacts" / str(new_art.id)).exists()
            detail = await service.detail(user, str(session.id))
            assert detail["trash"] == []
            audits = (
                await db.execute(
                    select(PluginAudit).where(PluginAudit.profile == "build-artifact")
                )
            ).scalars().all()
            actions = [a.action for a in audits]
            assert "restore" in actions and "purge" in actions
            assert any(
                a.action == "purge"
                and a.target == str(new_art.id)
                and a.detail.get("path") == "new.md"
                for a in audits
            )

            # ── 删除会话：清理剩余产物快照 blob ──
            out_dir = snapshots / "artifacts" / str(artifact.id)
            assert list(out_dir.glob("*.blob"))
            await service.delete_session(user, str(session.id))
            assert not out_dir.exists() or list(out_dir.glob("*.blob")) == []
            remaining = (
                await db.execute(
                    select(ArtifactVersion).where(
                        ArtifactVersion.artifact_id == artifact.id
                    )
                )
            ).scalars().all()
            assert remaining == []

    _with_db(monkeypatch, run)


def test_failed_run_cleans_unsynced_staging_and_manifest(monkeypatch, tmp_path):
    snapshots = tmp_path / "snapshots"
    monkeypatch.setenv("AMETRINE_BUILD_ARTIFACT_SNAPSHOTS", str(snapshots))

    async def run(factory):
        seed = await _seed(factory, tmp_path)
        async with factory() as db:
            user = await db.get(User, seed.user.id)
            session = await db.get(BuildSession, seed.session.id)
            service = BuildService(db)
            run_row = await service.reserve_run(user, session, "abort before sync")
            staging = snapshots / "staging" / str(run_row.id)
            assert staging.exists()
            await service.finish_run(run_row.id, status="failed", error="boom")
            assert not staging.exists()
            refreshed = await db.get(BuildRun, run_row.id)
            assert "pre_artifacts" not in (refreshed.meta or {})
            assert refreshed.status == "failed"

    _with_db(monkeypatch, run)
