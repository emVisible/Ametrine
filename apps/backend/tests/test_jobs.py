"""M5：统一 job 原语、worker 注册表、PaEffect 投递与健康快照。"""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.agent import health as agent_health
from src.agent.controller import get_agent_health
from src.config import postgre_addr
from src.jobs.queue import (
    backlog_stats,
    claim_one,
    complete_row,
    fail_row,
    recover_stale,
)
from src.jobs.registry import WorkerRegistry, get_worker_registry, set_worker_registry
from src.models import (
    Base,
    BuildSession,
    BuildWorkspace,
    PaAttention,
    PaEffect,
    PaProjectJob,
    PaTask,
    PaTaskInput,
    Role,
    User,
)
from src.pa import effects_worker, project_sync
from src.pa.service import PaTaskService


def _with_db(monkeypatch, callback):
    schema = f"test_jobs_{uuid.uuid4().hex[:8]}"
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


async def _seed(factory, tmp_path):
    async with factory() as db:
        db.add_all([Role(id=1, name="user"), Role(id=3, name="admin")])
        await db.flush()
        user = User(
            name=f"u-{uuid.uuid4().hex[:6]}", password="x", role_id=1,
            is_active=True, token_version=0, preferences={},
        )
        admin = User(
            name=f"a-{uuid.uuid4().hex[:6]}", password="x", role_id=3,
            is_active=True, token_version=0, preferences={},
        )
        db.add_all([user, admin])
        await db.flush()
        ws = BuildWorkspace(
            user_id=user.id, name="Repo", path=str(tmp_path), root_path=str(tmp_path),
            slug=f"repo-{uuid.uuid4().hex[:5]}", capabilities={},
        )
        db.add(ws)
        await db.flush()
        session = BuildSession(
            workspace_id=ws.id, user_id=user.id, title="s", kind="build", status="idle"
        )
        hidden = BuildSession(
            workspace_id=ws.id, user_id=user.id, title="Amy", kind="build", status="idle",
            meta={"surface": "amy", "conversation_id": "c1"},
        )
        db.add_all([session, hidden])
        await db.commit()
        for row in (user, admin, ws, session, hidden):
            await db.refresh(row)
        return SimpleNamespace(
            user=user, admin=admin, workspace=ws, session=session, hidden=hidden
        )


class FakeSupervisor:
    def __init__(self, *, fail: bool = False):
        self.started = []
        self.fail = fail

    async def start_turn(self, user, session_id, prompt, attachments=None, *, mode="queue", **kwargs):
        self.started.append(
            {"user_id": user.id, "session_id": str(session_id), "prompt": prompt, "mode": mode}
        )
        if self.fail:
            raise RuntimeError("HTTP 503 unavailable")
        return {"run_id": str(uuid.uuid4()), "session_id": str(session_id)}


def test_queue_primitives_claim_concurrency_fail_backoff_and_recover(monkeypatch, tmp_path):
    async def run(factory, engine):
        seed = await _seed(factory, tmp_path)
        async with factory() as db:
            for idx in range(3):
                db.add(
                    PaProjectJob(
                        workspace_id=seed.workspace.id,
                        session_id=seed.session.id,
                        user_id=seed.user.id,
                        kind="checkpoint",
                        dedupe_key=f"k-{idx}",
                        payload={},
                        status="pending",
                        attempts=0,
                        max_attempts=2,
                        available_at=datetime.now(timezone.utc) - timedelta(seconds=1),
                    )
                )
            await db.commit()

        async def claim_once():
            async with factory() as db:
                return await claim_one(db, PaProjectJob)

        claimed = await asyncio.gather(claim_once(), claim_once())
        ids = [row.id for row in claimed if row is not None]
        assert len(ids) == 2 and len(set(ids)) == 2
        for row in (r for r in claimed if r is not None):
            assert row.status == "running" and row.attempts == 1 and row.locked_at is not None
            assert row is not None

        # fail backoff -> pending；二次失败（attempts >= max_attempts）-> failed
        async with factory() as db:
            row = await db.get(PaProjectJob, ids[0])
            row = await fail_row(
                db, PaProjectJob, row, "boom", backoff_fn=lambda a: 30, now=row.locked_at
            )
            assert row.status == "pending" and row.attempts == 1
            assert row.locked_at is None
            assert row.available_at > datetime.now(timezone.utc)
            # 到期后再次领取失败 -> failed 终态
            row.available_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            await db.commit()
            row = await claim_one(db, PaProjectJob)
            assert row is not None and row.id == ids[0] and row.attempts == 2
            row = await fail_row(db, PaProjectJob, row, "boom2")
            assert row.status == "failed" and row.finished_at is not None
            assert "boom2" in row.last_error

        # stale running 恢复：未超时不动；超时且未达上限回 pending；达上限 failed
        async with factory() as db:
            old = datetime.now(timezone.utc) - timedelta(seconds=900)
            r1 = PaProjectJob(
                workspace_id=seed.workspace.id, session_id=seed.session.id,
                user_id=seed.user.id, kind="checkpoint", dedupe_key="stale-1",
                payload={}, status="running", attempts=1, max_attempts=3,
                locked_at=old, available_at=old,
            )
            r2 = PaProjectJob(
                workspace_id=seed.workspace.id, session_id=seed.session.id,
                user_id=seed.user.id, kind="checkpoint", dedupe_key="stale-2",
                payload={}, status="running", attempts=3, max_attempts=3,
                locked_at=old, available_at=old,
            )
            fresh = PaProjectJob(
                workspace_id=seed.workspace.id, session_id=seed.session.id,
                user_id=seed.user.id, kind="checkpoint", dedupe_key="fresh-1",
                payload={}, status="running", attempts=1, max_attempts=3,
                locked_at=datetime.now(timezone.utc),
                available_at=datetime.now(timezone.utc),
            )
            db.add_all([r1, r2, fresh])
            await db.commit()
            recovered = await recover_stale(db, PaProjectJob, stale_seconds=300)
            assert recovered == 2
            await db.refresh(r1)
            await db.refresh(r2)
            await db.refresh(fresh)
            assert r1.status == "pending" and r1.locked_at is None
            assert r2.status == "failed" and r2.finished_at is not None
            assert fresh.status == "running"
            complete_row(r1)
            assert r1.status == "done" and r1.last_error is None
            stats = backlog_stats([r1, r2, fresh], now=datetime.now(timezone.utc))
            assert stats["failed"] == 1 and stats["pending"] == 1

    _with_db(monkeypatch, run)


def test_project_sync_claim_and_stale_delegate_to_jobs_primitives(monkeypatch, tmp_path):
    async def run(factory, engine):
        seed = await _seed(factory, tmp_path)
        async with factory() as db:
            db.add(
                PaProjectJob(
                    workspace_id=seed.workspace.id, session_id=seed.session.id,
                    user_id=seed.user.id, kind="checkpoint", dedupe_key="ps-1",
                    payload={}, status="pending", attempts=0, max_attempts=3,
                    available_at=datetime.now(timezone.utc) - timedelta(seconds=1),
                )
            )
            await db.commit()
        async with factory() as db:
            row = await project_sync.claim_next_job(db)
            assert row is not None and row.status == "running"
            old = datetime.now(timezone.utc) - timedelta(seconds=900)
            row.locked_at = old
            await db.commit()
            assert await project_sync.recover_stale_jobs(db, stale_seconds=1) == 1
            await db.refresh(row)
            assert row.status == "pending" and row.locked_at is None

    _with_db(monkeypatch, run)


def test_effect_worker_delivers_task_input_retry_and_health(monkeypatch, tmp_path):
    async def run(factory, engine):
        seed = await _seed(factory, tmp_path)
        async with factory() as db:
            user = await db.get(User, seed.user.id)
            ws = await db.get(BuildWorkspace, seed.workspace.id)
            session = await db.get(BuildSession, seed.session.id)
            task = PaTask(
                user_id=user.id, title="T", goal="g", stage="queued",
                workspace_id=ws.id, session_id=session.id,
            )
            db.add(task)
            await db.commit()
            await db.refresh(task)

            svc = PaTaskService(db)
            queued = await svc.enqueue_task_input(
                user, str(task.id), text="补充要求", request_id="req-1"
            )
            assert queued["status"] == "pending"
            effects = (await db.execute(select(PaEffect))).scalars().all()
            assert len(effects) == 1 and effects[0].status == "pending"

            sup = FakeSupervisor()
            result = await effects_worker.process_next_effect(db, supervisor=sup)
            assert result is not None and result["processed"] is True
            assert sup.started and sup.started[0]["prompt"] == "补充要求"
            assert sup.started[0]["session_id"] == str(session.id)
            effect = await db.get(PaEffect, effects[0].id)
            assert effect.status == "done"
            input_row = (await db.execute(select(PaTaskInput))).scalars().one()
            assert input_row.status == "delivered"
            await db.refresh(task)
            assert task.stage == "working"

            # 失败：supervisor 抛 503 -> 可重试，留在 pending 并带 last_error
            task2 = PaTask(
                user_id=user.id, title="T2", goal="g", stage="queued",
                workspace_id=ws.id, session_id=session.id,
            )
            db.add(task2)
            await db.commit()
            await db.refresh(task2)
            await svc.enqueue_task_input(
                user, str(task2.id), text="会失败", request_id="req-2"
            )
            bad = FakeSupervisor(fail=True)
            result2 = await effects_worker.process_next_effect(db, supervisor=bad)
            assert result2 is not None and result2["processed"] is False
            assert "error" in result2
            effect2 = await db.get(PaEffect, uuid.UUID(result2["effect_id"]))
            assert effect2.status == "pending" and effect2.attempts == 1
            assert effect2.available_at > datetime.now(timezone.utc)
            assert "503" in (effect2.last_error or "")
            # stale running effect 恢复
            effect2.status = "running"
            effect2.updated_at = datetime.now(timezone.utc) - timedelta(seconds=900)
            await db.commit()
            assert await effects_worker.recover_stale_effects(db, stale_seconds=60) == 1
            await db.refresh(effect2)
            assert effect2.status == "pending"

            # 健康快照：普通用户只看自己；admin 看全局与 worker；无敏感路径/密钥
            db.add_all(
                [
                    PaProjectJob(
                        workspace_id=ws.id, session_id=session.id, user_id=user.id,
                        kind="checkpoint", dedupe_key="h1", payload={}, status="pending",
                        attempts=0, max_attempts=3,
                        available_at=datetime.now(timezone.utc),
                    ),
                    PaProjectJob(
                        workspace_id=ws.id, session_id=session.id, user_id=user.id,
                        kind="checkpoint", dedupe_key="h2", payload={}, status="failed",
                        attempts=3, max_attempts=3,
                        available_at=datetime.now(timezone.utc),
                    ),
                    PaAttention(
                        user_id=user.id, kind="approval", human_action="approve",
                        status="pending", workspace_id=ws.id, session_id=session.id,
                    ),
                ]
            )
            await db.commit()

            registry = WorkerRegistry(heartbeat_interval=0.05)

            async def sleeper():
                await asyncio.sleep(60)

            registry.register("sleeper", sleeper)
            await registry.start_all()
            await asyncio.sleep(0.08)
            snap = registry.snapshot()
            assert snap[0]["name"] == "sleeper" and snap[0]["status"] == "running"
            assert snap[0]["alive"] is True and snap[0]["last_heartbeat"] is not None
            stopped = await registry.stop_all(timeout=1.0)
            assert stopped == ["sleeper"]
            assert registry.snapshot()[0]["status"] == "stopped"

            # 单 worker 失败不影响其他
            reg2 = WorkerRegistry(heartbeat_interval=0.05)

            async def boom():
                raise RuntimeError("worker boom")

            async def ok_worker():
                await asyncio.sleep(60)

            reg2.register("boom", boom)
            reg2.register("ok", ok_worker)
            await reg2.start_all()
            await asyncio.sleep(0.05)
            states = {row["name"]: row for row in reg2.snapshot()}
            assert states["boom"]["status"] == "failed"
            assert "worker boom" in states["boom"]["last_error"]
            assert states["ok"]["status"] == "running"
            await reg2.stop_all(timeout=1.0)

            prev = get_worker_registry()
            set_worker_registry(reg2)
            try:
                user_row = await db.get(User, seed.user.id)
                admin_row = await db.get(User, seed.admin.id)
                user_health = await agent_health.agent_health_snapshot(
                    db, user_row, is_admin=False
                )
                admin_health = await agent_health.agent_health_snapshot(
                    db, admin_row, is_admin=True
                )
                assert user_health["workers"] == [] and user_health["workers_visible"] is False
                assert admin_health["workers_visible"] is True
                assert {w["name"] for w in admin_health["workers"]} == {"boom", "ok"}
                assert user_health["sessions"]["active_hidden"] == 1
                assert user_health["attention"]["pending"] == 1
                assert user_health["jobs"]["failed"] == 1
                assert user_health["jobs"]["pending"] >= 1
                assert user_health["effects"]["counts"].get("pending", 0) >= 1
                blob = str(user_health) + str(admin_health)
                for forbidden in (str(tmp_path), "password", "token", "secret"):
                    assert forbidden not in blob.lower()
                assert set(admin_health["runtime"]) >= {
                    "dsh_present", "build_bound", "build_degraded", "reason", "active_runtimes"
                }
            finally:
                set_worker_registry(prev)

    _with_db(monkeypatch, run)
