"""M4：PA facade 拆分、模块职责与列表投影批量查询/事实源回归。"""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path

import pytest
from sqlalchemy import event, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.build import service as build_service_module
from src.config import postgre_addr
from src.models import (
    Base,
    BuildWorkspace,
    PaAttention,
    PaProjectLog,
    PaProjectState,
    PaTask,
    PaTaskEvent,
    PaTaskInput,
    PaTaskReport,
    Role,
    User,
)
from src.pa import common, events, project_state, service as service_module
from src.pa.attention import AttentionMixin
from src.pa.dispatch import DispatchMixin
from src.pa.project_service import PaProjectService
from src.pa.reports import ReportsMixin
from src.pa.work_items import WorkItemsMixin


async def _noop_record(**kwargs):
    return None


def _with_db(monkeypatch, callback):
    monkeypatch.setattr(build_service_module.activity, "record", _noop_record)
    schema = f"test_pa_modules_{uuid.uuid4().hex[:8]}"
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
            return await callback(factory, engine)
        finally:
            await engine.dispose()
            async with admin.begin() as conn:
                await conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            await admin.dispose()

    return asyncio.run(run())


def test_pa_service_is_facade_over_split_mixins():
    assert issubclass(service_module.PaTaskService, WorkItemsMixin)
    assert issubclass(service_module.PaTaskService, DispatchMixin)
    assert issubclass(service_module.PaTaskService, AttentionMixin)
    assert issubclass(service_module.PaTaskService, ReportsMixin)
    # 代表方法按职责归位
    assert "primary_session_for" in DispatchMixin.__dict__
    assert "start_task" in DispatchMixin.__dict__
    assert "respond_attention" in AttentionMixin.__dict__
    assert "submit_report" in ReportsMixin.__dict__
    assert "control_task" in WorkItemsMixin.__dict__
    assert "list_tasks" in WorkItemsMixin.__dict__
    # 旧导入路径仍可用（service 只是薄 facade）
    assert service_module._task_prompt is common._task_prompt
    assert service_module.resolve_active_task is common.resolve_active_task
    assert service_module.DEFAULT_TASK_ACCEPTANCE == common.DEFAULT_TASK_ACCEPTANCE
    svc = service_module.PaTaskService(object())
    assert svc.db is not None
    assert isinstance(svc, WorkItemsMixin)
    # 没有从 facade 再长出实现方法
    source = Path(service_module.__file__).read_text()
    assert "async def _create_task" not in source
    assert "async def respond_attention" not in source


def test_task_event_single_writer_and_project_log_dedupe(monkeypatch, tmp_path):
    async def run(factory, engine):
        async with factory() as db:
            db.add(Role(id=1, name="user"))
            await db.flush()
            user = User(
                name=f"u-{uuid.uuid4().hex[:6]}",
                password="x",
                role_id=1,
                is_active=True,
                token_version=0,
                preferences={},
            )
            db.add(user)
            await db.flush()
            ws = BuildWorkspace(
                user_id=user.id,
                name="Repo",
                path=str(tmp_path),
                root_path=str(tmp_path),
                slug=f"repo-{uuid.uuid4().hex[:5]}",
                capabilities={},
            )
            db.add(ws)
            await db.flush()
            task = PaTask(
                user_id=user.id, tenant_id=None, title="T", goal="g",
                workspace_id=ws.id, stage="working",
            )
            db.add(task)
            await db.commit()
            await db.refresh(user)
            await db.refresh(ws)
            await db.refresh(task)

            svc = service_module.PaTaskService(db)
            e1 = await svc._append_event(task.id, "task/start", {"step": 1})
            e2 = await svc._append_event(task.id, "task/progress", {"step": 2})
            direct = await events.append_task_event(db, task.id, "task/direct", {"x": True})
            rows = (
                await db.execute(
                    select(PaTaskEvent)
                    .where(PaTaskEvent.task_id == task.id)
                    .order_by(PaTaskEvent.seq.asc())
                )
            ).scalars().all()
            assert [row.seq for row in rows] == [1, 2, 3]
            assert [row.type for row in rows] == ["task/start", "task/progress", "task/direct"]
            assert e1.seq == 1 and e2.seq == 2 and direct.seq == 3

            log1, state1 = await project_state.append_project_log(
                db,
                workspace_id=ws.id,
                user_id=user.id,
                kind="note",
                status="applied",
                summary="幂等笔记",
                payload={"text": "幂等笔记"},
                dedupe_key="note-dedupe-1",
            )
            log2, state2 = await project_state.append_project_log(
                db,
                workspace_id=ws.id,
                user_id=user.id,
                kind="note",
                status="applied",
                summary="幂等笔记",
                payload={"text": "幂等笔记"},
                dedupe_key="note-dedupe-1",
            )
            assert log1.id == log2.id and state2 is None
            count = len(
                (
                    await db.execute(
                        select(PaProjectLog).where(
                            PaProjectLog.workspace_id == ws.id,
                            PaProjectLog.dedupe_key == "note-dedupe-1",
                        )
                    )
                ).scalars().all()
            )
            assert count == 1
            online = await db.get(PaProjectState, ws.id)
            assert online is not None
            rebuilt = await project_state.rebuild_project_state(
                db, ws.id, user_id=user.id, tenant_id=None
            )
            assert rebuilt.state["notes"] == online.state["notes"]
            assert rebuilt.revision == online.revision

    _with_db(monkeypatch, run)


def test_list_projects_query_count_is_constant(monkeypatch, tmp_path):
    async def run(factory, engine):
        async with factory() as db:
            db.add(Role(id=1, name="user"))
            await db.flush()
            users = []
            for idx, count in enumerate((1, 5)):
                user = User(
                    name=f"u{idx}-{uuid.uuid4().hex[:6]}",
                    password="x",
                    role_id=1,
                    is_active=True,
                    token_version=0,
                    preferences={},
                )
                db.add(user)
                await db.flush()
                for n in range(count):
                    root = tmp_path / f"u{idx}-{n}"
                    root.mkdir(parents=True, exist_ok=True)
                    ws = BuildWorkspace(
                        user_id=user.id,
                        name=f"Proj {n}",
                        path=str(root),
                        root_path=str(root),
                        slug=f"p-{idx}-{n}-{uuid.uuid4().hex[:4]}",
                        capabilities={},
                    )
                    db.add(ws)
                    await db.flush()
                    await project_state.append_project_log(
                        db,
                        workspace_id=ws.id,
                        user_id=user.id,
                        kind="note",
                        status="applied",
                        summary=f"note {n}",
                        payload={"text": f"note {n}"},
                        dedupe_key=f"note-{ws.id}",
                    )
                    await project_state.append_project_log(
                        db,
                        workspace_id=ws.id,
                        user_id=user.id,
                        kind="decision",
                        status="candidate",
                        summary=f"cand {n}",
                        payload={"text": f"cand {n}"},
                    )
                    db.add(
                        PaAttention(
                            user_id=user.id,
                            kind="question",
                            human_action="q",
                            status="pending",
                            workspace_id=ws.id,
                        )
                    )
                db.add(user)
                users.append(user)
            await db.commit()
            for user in users:
                await db.refresh(user)
            ids = [u.id for u in users]

        counts = []
        for uid in ids:
            selects = []

            def _count(conn, cursor, statement, parameters, context, executemany):
                if statement.lstrip().upper().startswith("SELECT"):
                    selects.append(statement)

            event.listen(engine.sync_engine, "before_cursor_execute", _count)
            try:
                async with factory() as db:
                    user = await db.get(User, uid)
                    listing = await PaProjectService(db).list_projects(user)
                    counts.append(len(selects))
                    expected = 1 if uid == ids[0] else 5
                    assert len(listing["items"]) == expected
                    for item in listing["items"]:
                        assert item["pending_attention_count"] == 1
                        assert item["state"]["pending_candidates"] == 1
                        assert item["primary_session"] is None
            finally:
                event.remove(engine.sync_engine, "before_cursor_execute", _count)
        # 1 个项目与 5 个项目查询次数相同（无逐项 N+1）；且总查询数在常数上限内
        assert counts[0] == counts[1], counts
        assert counts[0] <= 10, counts

    _with_db(monkeypatch, run)


def test_get_project_task_views_batched_constant_queries(monkeypatch, tmp_path):
    async def run(factory, engine):
        async with factory() as db:
            db.add(Role(id=1, name="user"))
            await db.flush()
            users = []
            for idx, task_count in enumerate((1, 5)):
                user = User(
                    name=f"g{idx}-{uuid.uuid4().hex[:6]}",
                    password="x", role_id=1, is_active=True, token_version=0, preferences={},
                )
                db.add(user)
                await db.flush()
                root = tmp_path / f"g{idx}"
                root.mkdir(parents=True, exist_ok=True)
                ws = BuildWorkspace(
                    user_id=user.id, name=f"Project {idx}", path=str(root),
                    root_path=str(root), slug=f"g-{idx}-{uuid.uuid4().hex[:4]}",
                    capabilities={},
                )
                db.add(ws)
                await db.flush()
                for n in range(task_count):
                    task = PaTask(
                        user_id=user.id, title=f"T{n}", goal="g", stage="working",
                        workspace_id=ws.id,
                    )
                    db.add(task)
                    await db.flush()
                    db.add(
                        PaTaskReport(
                            task_id=task.id, state="progress", summary=f"summary {n}",
                            source="worker", evidence={}, usage={},
                        )
                    )
                    db.add(
                        PaAttention(
                            task_id=task.id, user_id=user.id, workspace_id=ws.id,
                            kind="question", human_action=f"q {n}", status="pending",
                        )
                    )
                    db.add(
                        PaTaskInput(
                            task_id=task.id, kind="message", text=f"input {n}",
                            status="done",
                        )
                    )
                users.append((user, ws))
            await db.commit()
            ids = [(u.id, w.id) for u, w in users]

        counts = []
        for uid, wid in ids:
            selects = []

            def _count(conn, cursor, statement, parameters, context, executemany):
                if statement.lstrip().upper().startswith("SELECT"):
                    selects.append(statement)

            event.listen(engine.sync_engine, "before_cursor_execute", _count)
            try:
                async with factory() as db:
                    user = await db.get(User, uid)
                    detail = await PaProjectService(db).get_project(user, str(wid))
                    counts.append(len(selects))
                    expected = 1 if uid == ids[0][0] else 5
                    assert len(detail["tasks"]) == expected
                    for task in detail["tasks"]:
                        assert task["latest_report"] is not None
                        assert task["pending_attention"] is not None
            finally:
                event.remove(engine.sync_engine, "before_cursor_execute", _count)
        assert counts[0] == counts[1], counts

    _with_db(monkeypatch, run)
