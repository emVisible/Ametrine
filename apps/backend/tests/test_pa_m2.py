"""PA M2: 阶段机、worktree/prepare、槽位/后台占槽、durable effect/input、健康与 doctor。"""

from __future__ import annotations

import asyncio
import os
import subprocess
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.build import lock
from src.build.service import BuildService
from src.config import postgre_addr
from src.models import (
    Base,
    BuildRun,
    BuildSession,
    BuildWorkspace,
    PaAttention,
    PaEffect,
    PaTask,
    PaTaskInput,
    PaTaskReport,
    Role,
    User,
)
from src.pa import bridge as pa_bridge
from src.pa.dto import AttentionRespondIn, TaskControlIn, TaskInputIn, TaskReportIn, TaskSpecIn
from src.pa.service import PaTaskService


async def _noop_record(**kwargs):
    return None


def _with_db(monkeypatch, callback):
    from src.build import service as build_service_module

    monkeypatch.setattr(build_service_module.activity, "record", _noop_record)
    schema = f"test_pa_m2_{uuid.uuid4().hex[:8]}"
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


class _Ctx:
    def __init__(self, factory):
        self.session = factory()

    async def __aenter__(self):
        return await self.session.__aenter__()

    async def __aexit__(self, *args):
        return await self.session.__aexit__(*args)


class FakeSupervisor:
    def __init__(self):
        self.started: list[dict] = []
        self.continued: list[str] = []
        self.cancelled: list[str] = []
        self.fail_next: Exception | None = None

    async def start_turn(self, user, session_id, prompt, attachments=None, *, mode="queue", **kwargs):
        if self.fail_next is not None:
            error = self.fail_next
            self.fail_next = None
            raise error
        self.started.append(
            {
                "session_id": session_id,
                "prompt": prompt,
                "mode": mode,
                "context_refs": kwargs.get("context_refs"),
                "context_text": kwargs.get("context_text", ""),
            }
        )
        return {"run_id": str(uuid.uuid4()), "session_id": session_id}

    async def continue_session(self, user, session_id):
        self.continued.append(session_id)
        return {"run_id": str(uuid.uuid4()), "session_id": session_id}

    async def cancel_session(self, user, session_id):
        self.cancelled.append(session_id)
        return {"ok": True, "cancelled": True}


async def _seed(factory, tmp_path: Path, *, meta: dict | None = None, root: Path | None = None):
    async with factory() as db:
        db.add(Role(id=1, name="user"))
        await db.flush()
        user = User(
            name=f"pa2-{uuid.uuid4().hex[:6]}",
            password="x",
            role_id=1,
            is_active=True,
            token_version=0,
        )
        db.add(user)
        await db.flush()
        base = root or (tmp_path / "repo")
        base.mkdir(parents=True, exist_ok=True)
        workspace = BuildWorkspace(
            user_id=user.id,
            name="PA2 Repo",
            path=str(base),
            root_path=str(base),
            slug=f"pa2-{uuid.uuid4().hex[:6]}",
            capabilities={},
            meta=meta or {"managed": True},
        )
        db.add(workspace)
        await db.commit()
        await db.refresh(user)
        await db.refresh(workspace)
        return SimpleNamespace(user=user, workspace=workspace, base=base)


def _git(repo: Path, *args: str):
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "PA2",
        "GIT_AUTHOR_EMAIL": "pa2@example.com",
        "GIT_COMMITTER_NAME": "PA2",
        "GIT_COMMITTER_EMAIL": "pa2@example.com",
        "GIT_CONFIG_NOSYSTEM": "1",
    }
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    ).stdout.strip()


def test_pa_stage_machine_rows_hold_and_recovery(monkeypatch, tmp_path):
    monkeypatch.setenv("AMETRINE_PA_WORKER_SLOTS", "20")

    async def run(factory):
        seed = await _seed(factory, tmp_path)
        monkeypatch.setattr(pa_bridge, "async_session", lambda: _Ctx(factory))
        async with factory() as db:
            user = await db.get(User, seed.user.id)
            service = PaTaskService(db)
            sup = FakeSupervisor()
            spec = TaskSpecIn(
                title="Stage rows",
                goal="Exercise stages",
                project_ref={"project_id": str(seed.workspace.id)},
            )
            # queued：启动前必须释放 pa_task 行锁，否则 supervisor 新会话写 build_run 会死锁
            class _DbTouchSupervisor(FakeSupervisor):
                async def start_turn(
                    self, user, session_id, prompt, attachments=None, *, mode="queue", **kwargs
                ):
                    async with factory() as db2:
                        await db2.execute(text("SET LOCAL lock_timeout = '1s'"))
                        await db2.execute(
                            text("UPDATE pa_task SET updated_at = now() WHERE id = :tid"),
                            {"tid": str(queued.id)},
                        )
                        await db2.commit()
                    return await super().start_turn(
                        user, session_id, prompt, attachments, mode=mode, **kwargs
                    )

            queued = await service._create_task(user, spec, start=False)
            dq = await service.get_task(user, str(queued.id))
            assert dq["stage"] == "queued" and dq["allowed_actions"] == ["start", "stop"]
            started = await service.control_task(
                user, str(queued.id), TaskControlIn(action="start"), supervisor=_DbTouchSupervisor()
            )
            assert started["stage"] == "working"
            assert started["allowed_actions"] == ["steer", "stop"]

            # working
            task = await service._create_task(user, spec, start=True, supervisor=sup)
            detail = await service.get_task(user, str(task.id))
            assert detail["stage"] == "working"
            assert detail["allowed_actions"] == ["steer", "stop"]

            # needs_you: answer / approval / review
            q_att = await service.create_attention(
                task, {"kind": "question", "human_action": "Which?", "options": ["a", "b"]}
            )
            d = await service.get_task(user, str(task.id))
            assert d["stage"] == "needs_you" and d["stage_detail"] == "answer"
            assert d["allowed_actions"] == ["answer", "stop"]
            await service.respond_attention(
                user, q_att["id"], AttentionRespondIn(answer="a"), supervisor=sup
            )
            assert (await service.get_task(user, str(task.id)))["stage"] == "working"

            a_att = await service.create_attention(
                task, {"kind": "approval", "human_action": "Approve?"}
            )
            d = await service.get_task(user, str(task.id))
            assert d["stage_detail"] == "approval" and d["allowed_actions"] == ["answer", "stop"]
            await service.respond_attention(
                user, a_att["id"], AttentionRespondIn(outcome="allowed-once"), supervisor=sup
            )

            # waiting report -> review; duplicate waiting report reuses pending attention
            waiting = await service.submit_report(
                task, TaskReportIn(state="waiting", summary="need review", next_action="check"), source="worker"
            )
            d = await service.get_task(user, str(task.id))
            assert d["stage"] == "needs_you" and d["stage_detail"] == "review"
            assert d["allowed_actions"] == ["continue", "stop"]
            att_count = (
                await db.execute(select(PaAttention).where(PaAttention.task_id == task.id, PaAttention.status == "pending"))
            ).scalars().all()
            assert len(att_count) == 1
            await service.submit_report(
                task, TaskReportIn(state="waiting", summary="need review again"), source="worker"
            )
            att_count2 = (
                await db.execute(select(PaAttention).where(PaAttention.task_id == task.id, PaAttention.status == "pending"))
            ).scalars().all()
            assert len(att_count2) == 1

            # blocked report hold
            await service.submit_report(
                task, TaskReportIn(state="blocked", summary="blocked on dependency"), source="worker"
            )
            d = await service.get_task(user, str(task.id))
            assert d["stage"] == "blocked" and d["allowed_actions"] == ["continue", "stop"]

            # failed report hold
            await service.submit_report(
                task, TaskReportIn(state="failed", summary="boom"), source="worker"
            )
            d = await service.get_task(user, str(task.id))
            assert d["stage"] == "failed" and d["allowed_actions"] == ["retry", "stop"]

            # duplicate progress/ready reports don't misjudge
            retry_task = await service._create_task(user, spec, start=True, supervisor=sup)
            await service.submit_report(retry_task, TaskReportIn(state="progress", summary="p1"), source="worker")
            await service.submit_report(retry_task, TaskReportIn(state="progress", summary="p2"), source="worker")
            assert (await service.get_task(user, str(retry_task.id)))["stage"] == "working"
            await service.submit_report(
                retry_task,
                TaskReportIn(state="ready", summary="done", evidence={"pr": "https://github.com/x/y/pull/1"}),
                source="worker",
            )
            d = await service.get_task(user, str(retry_task.id))
            assert d["stage"] == "review_ready" and d["stage_detail"] == "pr"
            await service.submit_report(
                retry_task, TaskReportIn(state="ready", summary="done again"), source="worker"
            )
            assert (await service.get_task(user, str(retry_task.id)))["stage"] == "review_ready"

            # delivery failure -> blocked(delivery), explicit continue -> working
            task_del = await service._create_task(user, spec, start=True, supervisor=sup)
            db.add(
                PaTaskInput(
                    task_id=task_del.id,
                    kind="message",
                    text="lost",
                    status="failed",
                    finished_at=__import__("datetime").datetime.now(__import__("datetime").timezone.utc),
                )
            )
            await db.commit()
            d = await service.get_task(user, str(task_del.id))
            assert d["stage"] == "blocked" and d["stage_detail"] == "delivery"
            await service.control_task(
                user, str(task_del.id), TaskControlIn(action="continue", text="resume"), supervisor=sup
            )
            assert (await service.get_task(user, str(task_del.id)))["stage"] == "working"

            # restart interruption -> interrupted -> explicit continue recovering -> ready clears recovering
            task_int = await service._create_task(user, spec, start=True, supervisor=sup)
            sd = await service.get_task(user, str(task_int.id))
            sid = uuid.UUID(sd["build_session_id"])
            session_row = await db.get(BuildSession, sid)
            run = BuildRun(session_id=sid, task_id=task_int.id, status="running")
            db.add(run)
            session_row.status = "running"
            await db.commit()
            await db.refresh(run)
            build = BuildService(db)
            assert await build.recover_interrupted(str(sid), "restart") is True
            d = await service.get_task(user, str(task_int.id))
            assert d["stage"] == "interrupted" and d["allowed_actions"] == ["continue", "stop"]
            cont = await service.control_task(
                user, str(task_int.id), TaskControlIn(action="continue"), supervisor=sup
            )
            assert cont["stage"] == "working" and cont["stage_detail"] == "recovering"
            assert sup.continued[-1] == str(sid)
            await service.submit_report(
                task_int, TaskReportIn(state="ready", summary="recovered"), source="worker"
            )
            d = await service.get_task(user, str(task_int.id))
            assert d["stage"] == "review_ready" and d["stage_detail"] == ""

    _with_db(monkeypatch, run)


def test_pa_worktree_isolation_prepare_env_and_failure_no_retry(monkeypatch, tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "PA2")
    _git(repo, "config", "user.email", "pa2@example.com")
    (repo / "same.txt").write_text("origin\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "init")
    monkeypatch.setattr(lock, "project_roots", lambda: [tmp_path.resolve()])
    monkeypatch.setenv("AMETRINE_PA_WORKER_SLOTS", "20")
    prepare_cmd = (
        "printf '%s|%s|%s' \"$AMETRINE_PA_TASK_ID\" \"$AMETRINE_PA_TASK_DIR\" \"$AMETRINE_PA_PROJECT_ID\" > prepared.txt"
        " && env > env.txt"
    )

    async def run(factory):
        seed = await _seed(
            factory,
            tmp_path,
            root=repo,
            meta={"managed": True, "prepare_command": prepare_cmd},
        )
        async with factory() as db:
            user = await db.get(User, seed.user.id)
            service = PaTaskService(db)
            sup = FakeSupervisor()
            spec = TaskSpecIn(
                title="WT task",
                goal="Isolated work",
                project_ref={"project_id": str(seed.workspace.id), "workspace_mode": "worktree"},
            )
            t1 = await service._create_task(user, spec, start=True, supervisor=sup)
            t2 = await service._create_task(user, spec, start=True, supervisor=sup)
            d1 = await service.get_task(user, str(t1.id))
            d2 = await service.get_task(user, str(t2.id))
            w1 = d1["project_ref"]["workspace_id"]
            w2 = d2["project_ref"]["workspace_id"]
            assert w1 != w2 and w1 != str(seed.workspace.id)
            p1 = Path(d1["meta"]["worktree_path"])
            p2 = Path(d2["meta"]["worktree_path"])
            assert p1 != p2 and p1.is_dir() and p2.is_dir()
            assert (p1 / ".git").exists()
            assert d1["meta"]["prepare"]["status"] == "ok"
            assert d1["meta"]["prepare"]["exit_code"] == 0
            prepared = (p1 / "prepared.txt").read_text(encoding="utf-8")
            parts = prepared.split("|")
            assert parts[0] == str(t1.id)
            assert parts[1] == str(p1.resolve())
            assert parts[2] == str(seed.workspace.id)
            env_text = (p1 / "env.txt").read_text(encoding="utf-8")
            assert "AMETRINE_PA_TASK_ID=" in env_text
            assert "AMETRINE_PA_PROJECT_ID=" in env_text
            assert "AMETRINE_BUILD_TOKEN" not in env_text
            assert "SECRET" not in env_text and "TOKEN=" not in env_text
            # 两任务改同名文件互不污染，源仓库不变
            (p1 / "same.txt").write_text("task-1\n", encoding="utf-8")
            (p2 / "same.txt").write_text("task-2\n", encoding="utf-8")
            assert (p1 / "same.txt").read_text(encoding="utf-8") == "task-1\n"
            assert (p2 / "same.txt").read_text(encoding="utf-8") == "task-2\n"
            assert (repo / "same.txt").read_text(encoding="utf-8") == "origin\n"
            s1 = await db.get(BuildSession, uuid.UUID(d1["build_session_id"]))
            assert str(s1.workspace_id) == w1
            # worktree 内部工作区不出现在项目列表
            listed = await BuildService(db).list_workspaces(user)
            assert [row["id"] for row in listed] == [str(seed.workspace.id)]

            # prepare 失败：任务标 failed、不自动重试
            bad_repo = tmp_path / "bad"
            bad_repo.mkdir()
            bad_ws = BuildWorkspace(
                user_id=user.id,
                name="Bad prepare",
                path=str(bad_repo),
                root_path=str(bad_repo),
                slug=f"bad-{uuid.uuid4().hex[:6]}",
                capabilities={},
                meta={"managed": True, "prepare_command": "echo ran >> prepare-count.txt; exit 9"},
            )
            db.add(bad_ws)
            await db.commit()
            await db.refresh(bad_ws)
            bad_task = await service._create_task(
                user,
                TaskSpecIn(
                    title="Bad prepare",
                    goal="should fail once",
                    project_ref={"project_id": str(bad_ws.id)},
                ),
                start=True,
                supervisor=sup,
            )
            bad = await service.get_task(user, str(bad_task.id))
            assert bad["stage"] == "failed"
            assert bad["meta"]["last_error"]
            assert bad["latest_report"] is None
            assert bad["build_session_id"] is None
            # 不自动再跑 prepare
            await service.get_task(user, str(bad_task.id))
            await service.drain_queued_tasks(user, supervisor=sup)
            count = (bad_repo / "prepare-count.txt").read_text(encoding="utf-8").strip().splitlines()
            assert len(count) == 1

    _with_db(monkeypatch, run)


def test_pa_slots_queue_human_priority_job_hold_and_effects(monkeypatch, tmp_path):
    monkeypatch.setenv("AMETRINE_PA_WORKER_SLOTS", "2")
    monkeypatch.setenv("AMETRINE_PA_EFFECT_BACKOFF_SECONDS", "5")

    async def run(factory):
        seed = await _seed(factory, tmp_path)
        monkeypatch.setattr(pa_bridge, "async_session", lambda: _Ctx(factory))
        async with factory() as db:
            user = await db.get(User, seed.user.id)
            service = PaTaskService(db)
            sup = FakeSupervisor()
            spec = TaskSpecIn(
                title="Slots",
                goal="Slot scheduling",
                project_ref={"project_id": str(seed.workspace.id)},
            )
            t1 = await service._create_task(user, spec, start=True, supervisor=sup)
            t2 = await service._create_task(user, spec, start=True, supervisor=sup)
            t3 = await service._create_task(user, spec, start=True, supervisor=sup)
            assert len(sup.started) == 2
            d3 = await service.get_task(user, str(t3.id))
            assert d3["stage"] == "queued" and d3["allowed_actions"] == ["start", "stop"]
            assert d3["meta"]["queued_for_slot"] is True
            started_wait = await service.control_task(
                user, str(t3.id), TaskControlIn(action="start"), supervisor=sup
            )
            assert started_wait["stage"] == "queued" and len(sup.started) == 2

            # human 优先槽：steer 不受 worker 槽位阻塞，request_id 幂等
            d1 = await service.get_task(user, str(t1.id))
            s1_id = uuid.UUID(d1["build_session_id"])
            before = len(sup.started)
            await service.control_task(
                user,
                str(t1.id),
                TaskControlIn(action="steer", text="human note", request_id="req-human-1"),
                supervisor=sup,
            )
            assert len(sup.started) == before + 1
            assert sup.started[-1]["mode"] == "steer"
            s1_row = await db.get(BuildSession, s1_id)
            await db.refresh(s1_row)
            assert "pa_human_priority" not in (s1_row.meta or {})
            await service.control_task(
                user,
                str(t1.id),
                TaskControlIn(action="steer", text="human note", request_id="req-human-1"),
                supervisor=sup,
            )
            assert len(sup.started) == before + 1  # 幂等，没有重复发送

            # 任务 1 结束但仍有后台 job 占槽 -> 排队任务继续等
            await service.submit_report(t1, TaskReportIn(state="ready", summary="done"), source="worker")
            await pa_bridge.on_job_event(
                str(s1_id), "job/registered", {"jobId": "job-1"}, supervisor=sup
            )
            d1 = await service.get_task(user, str(t1.id))
            assert d1["stage"] == "review_ready"
            assert d1["meta"]["running_jobs"] == 1
            active = await service._active_slot_count(user.id)
            assert active == 2  # t2 working + t1 仍在跑后台 job
            started = await service.drain_queued_tasks(user, supervisor=sup)
            assert started == []
            assert (await service.get_task(user, str(t3.id)))["stage"] == "queued"

            # job settled 释放槽位 -> 排队任务启动
            await pa_bridge.on_job_event(
                str(s1_id), "job/settled", {"jobId": "job-1"}, supervisor=sup
            )
            d1 = await service.get_task(user, str(t1.id))
            assert d1["meta"]["running_jobs"] == 0
            d3 = await service.get_task(user, str(t3.id))
            assert d3["stage"] == "working"
            assert len(sup.started) == before + 2

            # durable effect：dedupe、退避重试、dead、成功
            eff = await service.enqueue_effect(
                user, kind="demo", dedupe_key="demo:1", payload={"x": 1}, max_attempts=3
            )
            same = await service.enqueue_effect(
                user, kind="demo", dedupe_key="demo:1", payload={"x": 2}
            )
            assert same["id"] == eff["id"]
            claimed = await service.claim_effect(user)
            assert claimed["id"] == eff["id"] and claimed["attempts"] == 1
            await service.complete_effect(eff["id"])
            assert list((await service.list_effects(user))["items"])[0]["status"] == "done"

            retry_eff = await service.enqueue_effect(
                user, kind="demo2", dedupe_key="demo:retry", payload={}, max_attempts=2
            )
            c1 = await service.claim_effect(user)
            assert c1["id"] == retry_eff["id"]
            failed1 = await service.fail_effect(retry_eff["id"], "HTTP 503 unavailable")
            assert failed1["status"] == "pending" and failed1["attempts"] == 1
            from datetime import datetime, timezone
            assert datetime.fromisoformat(failed1["available_at"]) > datetime.now(timezone.utc)
            assert await service.claim_effect(user) is None
            future = datetime.fromisoformat(failed1["available_at"]) + __import__("datetime").timedelta(seconds=1)
            c2 = await service.claim_effect(user, now=future)
            assert c2["attempts"] == 2
            dead = await service.fail_effect(retry_eff["id"], "429 rate limited")
            assert dead["status"] == "dead" and dead["finished_at"]

            hard_eff = await service.enqueue_effect(
                user, kind="demo3", dedupe_key="demo:hard", payload={}
            )
            await service.claim_effect(user)
            hard = await service.fail_effect(hard_eff["id"], "422 unprocessable")
            assert hard["status"] == "failed"

            # task input：requestId 幂等 + blocked/failed hold
            task_hold = await service._create_task(user, spec, start=True, supervisor=sup)
            await service.submit_report(
                task_hold, TaskReportIn(state="failed", summary="hold me"), source="worker"
            )
            inp1 = await service.enqueue_task_input(
                user, str(task_hold.id), text="do more", request_id="req-inp-1"
            )
            inp2 = await service.enqueue_task_input(
                user, str(task_hold.id), text="do more", request_id="req-inp-1"
            )
            assert inp2["id"] == inp1["id"] and inp2.get("idempotent") is True
            effects = (await service.list_effects(user))["items"]
            input_eff = next(
                item for item in effects if item["dedupe_key"] == f"input:{inp1['id']}"
            )
            before = len(sup.started)
            held = await service.process_effect(input_eff["id"], sup)
            assert held["processed"] is False and held["held"] is True
            assert len(sup.started) == before
            # 显式 retry 解除 hold 后，自动输入才投递
            await service.control_task(
                user, str(task_hold.id), TaskControlIn(action="retry"), supervisor=sup
            )
            before = len(sup.started)
            delivered = await service.process_effect(input_eff["id"], sup)
            assert delivered["processed"] is True
            assert delivered["effect"]["status"] == "done"
            assert len(sup.started) == before + 1
            row = await db.get(PaTaskInput, uuid.UUID(inp1["id"]))
            await db.refresh(row)
            assert row.status == "delivered" and row.delivered_at is not None

            # 瞬态投递失败 -> 退避 not_due -> 成功后 done
            task_retry = await service._create_task(user, spec, start=True, supervisor=sup)
            inp3 = await service.enqueue_task_input(user, str(task_retry.id), text="retry me")
            eff3 = next(
                item
                for item in (await service.list_effects(user))["items"]
                if item["dedupe_key"] == f"input:{inp3['id']}"
            )
            sup.fail_next = RuntimeError("HTTP 503 temporarily unavailable")
            first_try = await service.process_effect(eff3["id"], sup)
            assert first_try["processed"] is False
            assert first_try["effect"]["status"] == "pending"
            not_due = await service.process_effect(eff3["id"], sup)
            assert not_due["processed"] is False and not_due.get("not_due") is True
            row_eff = await db.get(PaEffect, uuid.UUID(eff3["id"]))
            row_eff.available_at = __import__("datetime").datetime.now(
                __import__("datetime").timezone.utc
            ) - __import__("datetime").timedelta(seconds=1)
            await db.commit()
            second_try = await service.process_effect(eff3["id"], sup)
            assert second_try["processed"] is True and second_try["effect"]["status"] == "done"

            # 多任务过滤/分页/搜索/按时间
            listed = await service.list_tasks(user, stage="working", model="build", q="Slots", limit=2)
            assert listed["limit"] == 2 and listed["total"] >= 1
            assert all("Slots" in item["title"] for item in listed["items"])
            project_listed = await service.list_tasks(
                user, project_id=str(seed.workspace.id), limit=50
            )
            assert project_listed["total"] >= 4
            with pytest.raises(HTTPException) as bad_time:
                await service.list_tasks(user, since="not-a-date")
            assert bad_time.value.status_code == 422

    _with_db(monkeypatch, run)


def test_pa_health_actionable_error_recovery_and_single_failure_not_error(monkeypatch, tmp_path):
    monkeypatch.setenv("AMETRINE_PA_WORKER_SLOTS", "4")

    async def run(factory):
        seed = await _seed(factory, tmp_path)
        from src.inference import bindings as inference_bindings

        monkeypatch.setattr(
            inference_bindings,
            "current_spec",
            lambda role: SimpleNamespace(role=role, model="build-model") if role == "build" else None,
        )
        async with factory() as db:
            user = await db.get(User, seed.user.id)
            service = PaTaskService(db)
            sup = FakeSupervisor()
            spec = TaskSpecIn(
                title="Health",
                goal="health checks",
                project_ref={"project_id": str(seed.workspace.id)},
            )
            # 初始：source setup、其余 healthy → 整体 degraded 而非 error
            h = await service.health(user)
            by_key = {item["key"]: item for item in h["items"]}
            assert by_key["worker"]["status"] == "ready"
            assert by_key["task"]["status"] == "ready"
            assert by_key["effect"]["status"] == "ready"
            assert by_key["source"]["status"] == "setup"
            assert h["status"] == "degraded"
            assert all("fix" in item and "actionable" in item for item in h["items"])

            # 单次失败任务只是 warning，不算 service error
            t = await service._create_task(user, spec, start=True, supervisor=sup)
            await service.submit_report(t, TaskReportIn(state="failed", summary="one failure"), source="worker")
            h = await service.health(user)
            by_key = {item["key"]: item for item in h["items"]}
            assert by_key["task"]["status"] == "warning"
            assert h["status"] != "error"

            # effect dead → error；处理完成后恢复
            eff = await service.enqueue_effect(user, kind="x", dedupe_key="h:dead", payload={})
            await service.claim_effect(user)
            await service.fail_effect(eff["id"], "422 fatal")
            h = await service.health(user)
            by_key = {item["key"]: item for item in h["items"]}
            assert by_key["effect"]["status"] == "error" and h["status"] == "error"
            await service.complete_effect(eff["id"])
            h = await service.health(user)
            assert {item["key"]: item for item in h["items"]}["effect"]["status"] == "ready"

            # 过期未处理 attention → error；关闭后恢复
            from datetime import datetime, timedelta, timezone

            att = PaAttention(
                task_id=t.id,
                user_id=user.id,
                kind="question",
                human_action="overdue",
                status="pending",
                expires_at=datetime.now(timezone.utc) - timedelta(minutes=1),
            )
            db.add(att)
            await db.commit()
            await db.refresh(att)
            h = await service.health(user)
            assert {item["key"]: item for item in h["items"]}["attention"]["status"] == "error"
            await service.mark_attention_closed(att.id, status="expired")
            h = await service.health(user)
            assert {item["key"]: item for item in h["items"]}["attention"]["status"] == "ready"

            # build 未绑定 → worker error actionable
            monkeypatch.setattr(inference_bindings, "current_spec", lambda role: None)
            h = await service.health(user)
            worker = {item["key"]: item for item in h["items"]}["worker"]
            assert worker["status"] == "error" and worker["actionable"] == "need_setup"
            assert "模型推理" in worker["fix"]

    _with_db(monkeypatch, run)
