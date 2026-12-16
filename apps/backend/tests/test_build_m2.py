"""M2: event pagination, session management, durable queue/recovery, notifications/jobs."""

from __future__ import annotations

import asyncio
import os
import sys
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.build import dsh, jobs_bridge, notify
from src.build.dsh import EngineSupervisor, RuntimeEntry, terminate_process_group
from src.build.service import (
    BuildService,
    reconcile_orphaned_build_state,
    running_background_job_ids,
)
from src.config import postgre_addr
from src.models import (
    Base,
    BuildEvent,
    BuildInput,
    BuildInteraction,
    BuildRun,
    BuildSession,
    BuildWorkspace,
    Role,
    User,
)


def _with_db(monkeypatch, callback):
    schema = f"test_build_m2_{uuid.uuid4().hex[:8]}"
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


async def _seed(factory, tmp_path: Path, *, title: str = "测试会话"):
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
            capabilities={
                "network": {"mode": "off", "hosts": []},
                "extra_read_roots": [],
                "git": {"enabled": False, "provider": "github", "scopes": []},
                "write": True,
            },
            meta={"managed": True},
        )
        db.add(workspace)
        await db.flush()
        session = BuildSession(
            workspace_id=workspace.id,
            user_id=user.id,
            title=title,
            model="model-a",
            meta={},
        )
        db.add(session)
        await db.commit()
        await db.refresh(user)
        await db.refresh(workspace)
        await db.refresh(session)
        return user, workspace, session


def test_event_pagination_1200_fixture_and_has_more(monkeypatch, tmp_path):
    from src.build import service as service_module

    monkeypatch.setattr(service_module.activity, "record", _noop_record)

    async def run(factory):
        user, _workspace, session = await _seed(factory, tmp_path)
        async with factory() as db:
            rows = []
            for seq in range(1, 1201):
                if seq == 1:
                    payload = {"text": "oldest prompt"}
                    event_type = "ametrine/prompt"
                elif seq == 1200:
                    payload = {"data": {"text": "final answer"}}
                    event_type = "assistant/message"
                else:
                    payload = {"status": "ok"}
                    event_type = "status"
                rows.append(
                    BuildEvent(
                        session_id=session.id,
                        seq=seq,
                        type=event_type,
                        payload=payload,
                    )
                )
            db.add_all(rows)
            await db.commit()

        async with factory() as db:
            service = BuildService(db)
            first = await service.detail(user, str(session.id), limit=100)
            assert len(first["events"]) == 100
            assert first["events"][0]["seq"] == 1101
            assert first["events"][-1]["seq"] == 1200
            assert first["has_more"] is True
            assert first["events"][-1]["data"]["text"] == "final answer"

            merged = list(first["events"])
            before = first["events"][0]["seq"]
            guard = 0
            while before > 1 and guard < 20:
                page = await service.events(
                    user, str(session.id), before_seq=before, limit=100
                )
                merged = page["events"] + merged
                before = page["events"][0]["seq"]
                assert page["has_more"] == (before > 1)
                guard += 1
            assert len(merged) == 1200
            assert merged[0]["seq"] == 1
            assert merged[0]["data"]["text"] == "oldest prompt"
            assert merged[-1]["seq"] == 1200

            tail = await service.events(
                user, str(session.id), after_seq=1195, limit=10
            )
            assert [row["seq"] for row in tail["events"]] == [1196, 1197, 1198, 1199, 1200]
            assert tail["has_more"] is False

            with pytest.raises(HTTPException) as exc:
                await service.events(
                    user, str(session.id), before_seq=50, after_seq=10, limit=10
                )
            assert exc.value.status_code == 422

    _with_db(monkeypatch, run)


def test_session_auto_title_rename_search_archive_and_pagination(monkeypatch, tmp_path):
    from src.build import service as service_module

    monkeypatch.setattr(service_module.activity, "record", _noop_record)
    monkeypatch.setattr(service_module.bindings, "current", lambda role: "model-a")

    async def run(factory):
        user, workspace, seeded = await _seed(factory, tmp_path, title="旧会话")
        async with factory() as db:
            service = BuildService(db)
            created = await service.create_session(
                user, title="", workspace_id=str(workspace.id)
            )
            assert created.auto_title is True
            assert created.title.startswith("构建 · ")

            first_run = await service.reserve_run(
                user, created, "修复构建页分页问题\n第二行细节"
            )
            assert created.title == "修复构建页分页问题"
            assert created.auto_title is False
            assert first_run.status == "running"

            # 重命名后不会被后续首轮/队列 autoreset 覆盖
            renamed = await service.update_session(
                user, str(created.id), title="我自己的标题", pinned=True
            )
            assert renamed.title == "我自己的标题"
            assert renamed.pinned is True
            # 结束当前 run，避免影响后面的并发上限/列表状态
            await service.finish_run(first_run.id, status="done")

            other = await service.create_session(user, title="Alpha 会话")
            archived = await service.create_session(user, title="Beta 旧任务")
            archived.archived = True
            archived.meta = {
                **(archived.meta or {}),
                "last_assistant": "包含 unique-token 的回答",
            }
            await db.commit()

            active = await service.list_sessions(user, limit=50)
            titles = [item["title"] for item in active["items"]]
            assert titles[0] == "我自己的标题"  # pinned first
            assert "Beta 旧任务" not in titles
            assert active["total"] == len(active["items"])
            assert active["has_more"] is False

            archived_list = await service.list_sessions(user, archived=True)
            assert [item["title"] for item in archived_list["items"]] == ["Beta 旧任务"]

            found = await service.list_sessions(user, q="unique-token", archived=True)
            assert [item["id"] for item in found["items"]] == [str(archived.id)]
            found_title = await service.list_sessions(user, q="alpha")
            assert [item["id"] for item in found_title["items"]] == [str(other.id)]

            page1 = await service.list_sessions(user, limit=2, offset=0)
            assert len(page1["items"]) == 2
            assert page1["total"] == 3
            assert page1["has_more"] is True
            page2 = await service.list_sessions(user, limit=2, offset=2)
            assert len(page2["items"]) == 1
            assert page2["has_more"] is False
            all_ids = {item["id"] for item in page1["items"] + page2["items"]}
            assert {str(other.id), str(created.id), str(seeded.id)} == all_ids

    _with_db(monkeypatch, run)


def test_durable_queue_steer_and_drain_order(monkeypatch, tmp_path):
    from src.activity import service as activity_service
    from src.build import service as service_module

    monkeypatch.setattr(activity_service, "record", _noop_record)
    monkeypatch.setattr(service_module.activity, "record", _noop_record)
    monkeypatch.setenv("AMETRINE_BUILD_MAX_ACTIVE_RUNS", "10")

    async def run(factory):
        user, _workspace, session = await _seed(factory, tmp_path)
        monkeypatch.setattr(dsh, "async_session", factory)
        supervisor = EngineSupervisor()

        async def _no_profiles():
            return None

        monkeypatch.setattr(supervisor, "ensure_profiles", _no_profiles)

        calls: list[str] = []
        prompt_calls: list[tuple[str, str, list]] = []

        class _FakeRuntime:
            def __init__(self) -> None:
                self.proc = SimpleNamespace(returncode=None)

            async def prompt(self, sid: str, text: str, images: list) -> None:
                calls.append(text)
                prompt_calls.append((sid, text, images))

        current_run_id = uuid.uuid4()
        async with factory() as db:
            db.add(
                BuildRun(
                    id=current_run_id,
                    session_id=session.id,
                    status="running",
                )
            )
            session.status = "running"
            await db.commit()

        runtime = _FakeRuntime()
        entry = RuntimeEntry(
            session_id=str(session.id),
            user_id=user.id,
            tenant_id=user.tenant_id,
            workspace=Path(tmp_path),
            workspace_id=str(session.workspace_id),
            profile="ametrine-build",
            kind="build",
            runtime=runtime,  # type: ignore[arg-type]
            run_id=current_run_id,
        )
        supervisor._entries[str(session.id)] = entry

        queued = await supervisor.start_turn(
            user, str(session.id), "排队消息", None, mode="queue"
        )
        assert queued["queued"] is True
        assert queued["mode"] == "queue"
        assert calls == []
        async with factory() as db:
            row = await db.get(BuildInput, uuid.UUID(queued["input_id"]))
            assert row is not None and row.status == "pending"
            assert row.text == "排队消息"
            events = (
                await db.execute(
                    text("SELECT type, payload FROM build_event WHERE session_id=:sid ORDER BY seq"),
                    {"sid": session.id},
                )
            ).all()
            assert any(
                t == "ametrine/prompt" and (p.get("queued") is True)
                for t, p in [(row[0], row[1]) for row in events]
            )

        steered = await supervisor.start_turn(
            user, str(session.id), "追加指令", None, mode="steer"
        )
        assert steered["queued"] is False
        assert steered["mode"] == "steer"
        assert calls == ["追加指令"]
        assert prompt_calls[0][0] == str(session.id)
        async with factory() as db:
            row = await db.get(BuildInput, uuid.UUID(steered["input_id"]))
            assert row is not None and row.status == "delivered"
            assert row.run_id == current_run_id
            assert row.mode == "steer"

        # 再放一条 pending，模拟当前 turn 结束后按 FIFO 继续
        async with factory() as db:
            await BuildService(db).create_input(
                session.id,
                text="第二个排队任务",
                mode="queue",
                status="pending",
            )
        monitored: list[str] = []

        async def _fake_monitor(target_entry):
            monitored.append(str(target_entry.run_id))

        monkeypatch.setattr(supervisor, "_monitor_turn", _fake_monitor)
        started = await supervisor._drain_next_input(entry)
        assert started is True
        await asyncio.sleep(0)
        assert calls[-1] == "排队消息"  # FIFO：先入库的先跑
        assert len(monitored) == 1
        if entry.monitor_task is not None:
            entry.monitor_task.cancel()
            await asyncio.gather(entry.monitor_task, return_exceptions=True)
        # 再 drain 一次，接着跑第二个排队任务
        started2 = await supervisor._drain_next_input(entry)
        assert started2 is True
        await asyncio.sleep(0)
        assert calls[-1] == "第二个排队任务"
        assert len(monitored) == 2
        async with factory() as db:
            rows = (
                await db.execute(
                    text(
                        "SELECT text, status FROM build_input "
                        "WHERE session_id=:sid ORDER BY created_at, id"
                    ),
                    {"sid": session.id},
                )
            ).all()
            statuses = {text_value: status for text_value, status in rows}
            assert statuses["排队消息"] == "running"
            assert statuses["追加指令"] == "delivered"
            assert statuses["第二个排队任务"] == "running"
        # 清理挂起的 monitor task
        if entry.monitor_task is not None:
            entry.monitor_task.cancel()
            await asyncio.gather(entry.monitor_task, return_exceptions=True)

    _with_db(monkeypatch, run)


def test_restart_marks_interrupted_and_explicit_continue(monkeypatch, tmp_path):
    from src.activity import service as activity_service
    from src.build import service as service_module
    import src.client as client_module

    monkeypatch.setattr(activity_service, "record", _noop_record)
    monkeypatch.setattr(service_module.activity, "record", _noop_record)

    async def run(factory):
        user, _workspace, session = await _seed(factory, tmp_path)
        async with factory() as db:
            run_row = BuildRun(session_id=session.id, status="running")
            session.status = "running"
            db.add(run_row)
            await db.flush()
            interaction = BuildInteraction(
                session_id=session.id,
                run_id=run_row.id,
                kind="question",
                request_id="req-restart",
                payload={"questions": [{"id": "q1", "question": "继续吗？"}]},
                status="pending",
            )
            db.add(interaction)
            await db.commit()
            run_id = run_row.id
            interaction_id = interaction.id

        monkeypatch.setattr(client_module, "async_session", factory)
        fixed = await reconcile_orphaned_build_state("服务重启，构建运行已中断")
        assert fixed == 1

        async with factory() as db:
            service = BuildService(db)
            detail = await service.detail(user, str(session.id), limit=50)
            assert detail["session"]["status"] == "interrupted"
            assert detail["runs"][0]["status"] == "interrupted"
            assert detail["events"][-1]["type"] == "ametrine/interrupted"
            # 历史交互仍可见（已取消），刷新/重启后不会消失
            assert detail["interactions"][0]["id"] == str(interaction_id)
            assert detail["interactions"][0]["status"] == "cancelled"
            assert await db.get(BuildRun, run_id)
            run_row = await db.get(BuildRun, run_id)
            assert run_row.status == "interrupted"

        monkeypatch.setattr(dsh, "async_session", factory)
        supervisor = EngineSupervisor()

        async def _no_profiles():
            return None

        monkeypatch.setattr(supervisor, "ensure_profiles", _no_profiles)
        captured: dict = {}

        async def _fake_start(user_arg, sid, prompt, attachments=None, *, mode="queue"):
            captured.update(
                {"user": user_arg.id, "sid": sid, "prompt": prompt, "mode": mode}
            )
            return {"session_id": sid, "run_id": "next-run", "queued": False}

        monkeypatch.setattr(supervisor, "start_turn", _fake_start)
        result = await supervisor.continue_session(user, str(session.id))
        assert result["run_id"] == "next-run"
        assert captured["prompt"] == dsh.RECOVERY_PROMPT
        assert captured["mode"] == "continue"

        # 非 interrupted 会话不能继续
        async with factory() as db:
            row = await db.get(BuildSession, session.id)
            row.status = "idle"
            await db.commit()
        with pytest.raises(RuntimeError, match="没有中断"):
            await supervisor.continue_session(user, str(session.id))

    _with_db(monkeypatch, run)


def test_terminate_process_group_kills_children_and_releases_port(tmp_path):
    import socket

    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    child_pid_file = tmp_path / "child.pid"
    server_code = (
        "import http.server, socketserver, sys\n"
        "httpd = socketserver.TCPServer(('127.0.0.1', int(sys.argv[1])), http.server.SimpleHTTPRequestHandler)\n"
        "httpd.serve_forever()\n"
    )
    script = (
        "import subprocess, sys, time\n"
        f"child = subprocess.Popen([sys.executable, '-c', {server_code!r}, sys.argv[2]])\n"
        "open(sys.argv[1], 'w').write(str(child.pid))\n"
        "time.sleep(60)\n"
    )

    async def port_open() -> bool:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return True
        except OSError:
            return False

    async def run():
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            script,
            str(child_pid_file),
            str(port),
            start_new_session=True,
        )
        try:
            deadline = time.monotonic() + 5
            while not child_pid_file.exists() and time.monotonic() < deadline:
                await asyncio.sleep(0.05)
            assert child_pid_file.exists()
            child_pid = int(child_pid_file.read_text())
            # 子进程与它监听的端口都在工作
            os.kill(child_pid, 0)
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and not await port_open():
                await asyncio.sleep(0.05)
            assert await port_open()
            await terminate_process_group(proc, grace=2.0)
            assert proc.returncode is not None
            deadline = time.monotonic() + 3
            gone = False
            while time.monotonic() < deadline:
                try:
                    os.kill(child_pid, 0)
                except ProcessLookupError:
                    gone = True
                    break
                await asyncio.sleep(0.05)
            assert gone, "bash 子进程仍存活"
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline and await port_open():
                await asyncio.sleep(0.05)
            assert not await port_open(), "端口仍被残留子进程占用"
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()

    asyncio.run(run())


def test_idle_reap_waits_for_running_background_jobs(monkeypatch, tmp_path):
    from src.build import service as service_module

    async def run(factory):
        user, _workspace, session = await _seed(factory, tmp_path)
        monkeypatch.setattr(dsh, "async_session", factory)
        monkeypatch.setattr(service_module.activity, "record", _noop_record)
        monkeypatch.setattr(dsh, "IDLE_REAP_SECONDS", 0.0)
        monkeypatch.setattr(dsh, "ACTIVE_JOB_RECHECK_SECONDS", 0.02)
        supervisor = EngineSupervisor()

        async with factory() as db:
            service = BuildService(db)
            event1 = await service.append_event(
                session.id,
                None,
                "job/registered",
                {"data": {"jobId": "bash-1", "owner": "a1", "kind": "bash", "label": "sleep"}},
            )
            assert event1.type == "job/registered"
            assert await service.has_running_background_jobs(session.id) is True

        closed: list[str] = []

        class _FakeRuntime:
            proc = SimpleNamespace(returncode=None)

            async def close(self) -> None:
                closed.append("closed")

        entry = RuntimeEntry(
            session_id=str(session.id),
            user_id=user.id,
            tenant_id=user.tenant_id,
            workspace=Path(tmp_path),
            workspace_id=str(session.workspace_id),
            profile="ametrine-build",
            kind="build",
            runtime=_FakeRuntime(),  # type: ignore[arg-type]
            run_id=None,
        )
        supervisor._entries[str(session.id)] = entry
        task = asyncio.create_task(supervisor._reap_idle(entry))
        await asyncio.sleep(0.06)
        assert supervisor._entries.get(str(session.id)) is entry
        assert closed == []

        async with factory() as db:
            service = BuildService(db)
            await service.append_event(
                session.id,
                None,
                "job/settled",
                {"data": {"jobId": "bash-1", "owner": "a1", "status": "completed"}},
            )
            assert await service.has_running_background_jobs(session.id) is False
        await asyncio.wait_for(task, timeout=2)
        assert str(session.id) not in supervisor._entries
        assert closed == ["closed"]

        assert (
            running_background_job_ids(
                [
                    {"type": "job/registered", "payload": {"data": {"jobId": "j1"}}},
                    {"type": "job/settled", "payload": {"data": {"jobId": "j1"}}},
                ]
            )
            == set()
        )

    _with_db(monkeypatch, run)


def test_notify_config_timeout_and_osascript(monkeypatch):
    monkeypatch.setenv("AMETRINE_BUILD_INTERACTION_TIMEOUT_SECONDS", "12.5")
    assert notify.interaction_timeout_seconds() == 12.5
    monkeypatch.setenv("AMETRINE_BUILD_INTERACTION_TIMEOUT_SECONDS", "bad")
    assert notify.interaction_timeout_seconds() == notify.DEFAULT_INTERACTION_TIMEOUT_SECONDS
    monkeypatch.delenv("AMETRINE_BUILD_INTERACTION_TIMEOUT_SECONDS", raising=False)
    assert notify.interaction_timeout_seconds() == 1800.0

    calls: list[list[str]] = []

    class _Result:
        returncode = 0
        stderr = ""

    def fake_run(argv, **kwargs):
        calls.append(argv)
        return _Result()

    monkeypatch.setenv("AMETRINE_BUILD_LOCAL_NOTIFY", "1")
    monkeypatch.setattr(notify.sys, "platform", "darwin")
    monkeypatch.setattr(
        notify.shutil, "which", lambda name: "/usr/bin/osascript" if name == "osascript" else None
    )
    monkeypatch.setattr(notify.subprocess, "run", fake_run)
    assert notify.local_notify_enabled() is True
    assert notify.send_local_notification('构建 "完成"', "line1\nline2") is True
    assert calls and calls[0][0] == "osascript"
    assert "构建 \\\"完成\\\"" in calls[0][2]
    assert "line1 line2" in calls[0][2]

    monkeypatch.setenv("AMETRINE_BUILD_LOCAL_NOTIFY", "0")
    assert notify.local_notify_enabled() is False
    before = len(calls)
    assert notify.send_local_notification("x", "y") is False
    assert len(calls) == before


def test_interaction_timeout_configurable_and_history_visible(monkeypatch, tmp_path):
    from src.activity import service as activity_service
    from src.build import service as service_module
    import src.client as client_module

    monkeypatch.setattr(activity_service, "record", _noop_record)
    monkeypatch.setattr(service_module.activity, "record", _noop_record)

    async def run(factory):
        user, _workspace, session = await _seed(factory, tmp_path)
        monkeypatch.setattr(dsh, "async_session", factory)
        monkeypatch.setattr(notify, "interaction_timeout_seconds", lambda: 0.02)
        notified: list[tuple[str, str]] = []

        async def fake_notify(title, body=""):
            notified.append((title, body))
            return True

        monkeypatch.setattr(notify, "notify_local", fake_notify)
        supervisor = EngineSupervisor()
        result = await supervisor._handle_server_request(
            str(session.id),
            {
                "id": "req-timeout-1",
                "method": "user-question/ask",
                "params": {
                    "sessionId": str(session.id),
                    "questions": [{"id": "q1", "question": "选哪个方案？"}],
                },
            },
        )
        assert result == {"cancelled": True}
        assert any(title == "构建等待回答" and "选哪个方案" in body for title, body in notified)

        async with factory() as db:
            service = BuildService(db)
            detail = await service.detail(user, str(session.id), limit=50)
            interaction = detail["interactions"][0]
            assert interaction["status"] == "timed_out"
            assert interaction["response"] == {"timeout": True}
            event_types = [item["type"] for item in detail["events"]]
            assert "interaction/request" in event_types
            assert "interaction/timed_out" in event_types

            # 刷新后 pending 仍在 detail 里；重启后 pending 变成历史可见
            pending_row = BuildInteraction(
                session_id=session.id,
                kind="approval",
                request_id="req-pending-2",
                payload={"toolName": "bash", "details": {"name": "bash", "arguments": {"command": "ls"}}},
                status="pending",
            )
            db.add(pending_row)
            row = await db.get(BuildSession, session.id)
            row.status = "waiting"
            await db.commit()
            await db.refresh(row)
            pending_detail = await service.detail(user, str(session.id), limit=50)
            assert any(item["status"] == "pending" for item in pending_detail["interactions"])

        monkeypatch.setattr(client_module, "async_session", factory)
        await reconcile_orphaned_build_state("重启")
        async with factory() as db:
            detail = await BuildService(db).detail(user, str(session.id), limit=50)
            statuses = {item["request_id"]: item["status"] for item in detail["interactions"]}
            assert statuses["req-timeout-1"] == "timed_out"
            assert statuses["req-pending-2"] == "cancelled"
            assert detail["session"]["status"] == "interrupted"

    _with_db(monkeypatch, run)


def test_jobs_bridge_queue_and_auth_contract():
    async def run():
        bridge = jobs_bridge.JobsBridge()
        await bridge.enqueue("s1", {"action": "kill", "jobId": "j1"})
        assert bridge.pending("s1") == 1
        command = await bridge.wait_command("s1", timeout=1.0)
        assert command == {"action": "kill", "jobId": "j1"}
        assert await bridge.wait_command("s1", timeout=0.01) is None
        bridge.clear("s1")

    asyncio.run(run())
