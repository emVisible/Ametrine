"""P0：工作区跨用户隔离与默认项目解析（真实 Postgres schema）。"""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.build import lock
from src.build import service as service_module
from src.build.projects import resolve_default_project
from src.build.service import BuildService
from src.config import postgre_addr
from src.models import Base, BuildWorkspace, Role, User
from src.pa.service import PaTaskService


def _with_db(monkeypatch, callback):
    schema = f"test_workspace_iso_{uuid.uuid4().hex[:8]}"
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


def _users():
    return [
        User(name=f"u-{uuid.uuid4().hex[:8]}", password="x", role_id=1, is_active=True, token_version=0)
        for _ in range(3)
    ]


def test_workspace_namespace_and_global_path_isolation(monkeypatch, tmp_path):
    allowed = tmp_path / "host-root"
    allowed.mkdir()
    monkeypatch.setenv("AMETRINE_BUILD_PROJECT_ROOTS", str(allowed))
    monkeypatch.setenv("AMETRINE_BUILD_PROJECTS_ROOT", str(allowed / "managed"))
    monkeypatch.setattr(service_module.activity, "record", _noop_record)

    shared_repo = allowed / "shared-repo"
    shared_repo.mkdir()

    async def run(factory):
        async with factory() as db:
            db.add(Role(id=1, name="user"))
            u1, u2, u3 = _users()
            db.add_all([u1, u2, u3])
            await db.commit()
            for row in (u1, u2, u3):
                await db.refresh(row)

            svc = BuildService(db)
            w1 = await svc.create_workspace(u1, name="Same", slug="same")
            w2 = await svc.create_workspace(u2, name="Same", slug="same")
            assert w1.path == str((allowed / "managed" / f"u{u1.id}" / "same").resolve())
            assert w2.path == str((allowed / "managed" / f"u{u2.id}" / "same").resolve())
            assert w1.path != w2.path

            # 绑定已有仓库：第一个账号可绑定，第二个账号不能复用同一路径
            bound = await svc.create_workspace(u1, name="Shared", path=str(shared_repo))
            assert bound.path == str(shared_repo.resolve())
            with pytest.raises(HTTPException) as dup:
                await svc.create_workspace(u2, name="Stolen", path=str(shared_repo))
            assert dup.value.status_code == 409

            # 不能绑定/读取另一个用户托管命名空间下的项目
            with pytest.raises(HTTPException) as other_ns:
                await svc.create_workspace(u2, name="Other NS", path=w1.path)
            assert other_ns.value.status_code == 422
            with pytest.raises(HTTPException) as bad_extra:
                await svc.update_workspace(
                    u2, str(w2.id),
                    capabilities_raw={"extra_read_roots": [w1.path]},
                    confirm=True,
                )
            assert bad_extra.value.status_code == 422

            # 默认项目按用户命名空间创建，并排除内部 worktree
            worktree = BuildWorkspace(
                user_id=u3.id,
                tenant_id=u3.tenant_id,
                name="internal worktree",
                path=str(allowed / "wt-u3"),
                root_path=str(allowed / "wt-u3"),
                slug="wt-u3",
                meta={"managed": True, "worktree_of": str(w1.id)},
            )
            (allowed / "wt-u3").mkdir()
            db.add(worktree)
            await db.commit()
            await db.refresh(worktree)
            default = await svc.ensure_workspace(u3)
            assert default.id != worktree.id
            assert default.path == str((allowed / "managed" / f"u{u3.id}" / "default").resolve())
            assert default.slug == "default"

            # PA 默认解析同样不会返回 worktree，而是默认用户项目
            u3_default = await resolve_default_project(db, u3)
            assert u3_default is not None and u3_default.id == default.id
            resolved = await PaTaskService(db)._resolve_workspace(u3, {})
            assert resolved.id != worktree.id
            assert resolved.id == default.id

            # 归档：默认列表/解析不再返回；禁止新建会话；恢复后可回到默认解析
            archived = await svc.update_workspace(
                u1, str(w1.id), archived=True, confirm=True
            )
            assert archived.archived_at is not None
            assert svc.serialize_workspace(archived)["archived"] is True
            assert [w["id"] for w in await svc.list_workspaces(u1)] == [str(bound.id)]
            with pytest.raises(HTTPException) as archived_session:
                await svc.create_session(u1, workspace_id=str(w1.id))
            assert archived_session.value.status_code == 409
            restored = await svc.update_workspace(u1, str(w1.id), archived=False, confirm=True)
            assert restored.archived_at is None
            assert str(w1.id) in [w["id"] for w in await svc.list_workspaces(u1)]

            # 永久删除：必须确认；绑定项目不动原目录；托管项目可显式删除托管目录
            with pytest.raises(HTTPException) as no_confirm:
                await svc.delete_workspace(u1, str(bound.id), confirm=False)
            assert no_confirm.value.status_code == 422
            with pytest.raises(HTTPException) as bind_files:
                await svc.delete_workspace(
                    u1, str(bound.id), confirm=True, delete_files=True
                )
            assert bind_files.value.status_code == 422
            deleted_bound = await svc.delete_workspace(u1, str(bound.id), confirm=True)
            assert deleted_bound["ok"] is True and deleted_bound["deleted_files"] is False
            assert shared_repo.is_dir()
            assert await db.get(BuildWorkspace, bound.id) is None

            temp = await svc.create_workspace(u1, name="Temp", slug="temp")
            temp_path = Path(temp.path)
            assert temp_path.is_dir()
            deleted_managed = await svc.delete_workspace(
                u1, str(temp.id), confirm=True, delete_files=True
            )
            assert deleted_managed["deleted_files"] is True
            assert not temp_path.exists()

    _with_db(monkeypatch, run)
