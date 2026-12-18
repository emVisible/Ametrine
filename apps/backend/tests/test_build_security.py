"""构建模式安全加固的回归测试。

这些用例刻意不依赖数据库与真实 dsh runtime：它们锁定「权限闸门、参数校验、
沙箱策略生成、审批详情解析」这些纯逻辑，真实进程边界由
`scripts/probe_build_sandbox.py` 与 `scripts/selfcheck_dsh.py` 覆盖。
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from src.build import control as control_module
from src.build import controller as build_controller
from src.build import gateway as gateway_module
from src.build import lock, plugin_controller as pc, runtime_sandbox
from src.build.controller import SessionCreateIn, build_session_create
from src.build.dsh import (EngineSupervisor, build_approval_payload,
                           sanitized_env)
from src.build.gateway import GatewayGrant
from src.build.preset_guard import guarded_preset_block
from src.build.service import (BuildService, _scan_workspace,
                               enforce_active_run_limit, enforce_session_limit,
                               max_active_runs, max_sessions)
from src.user import quota as quota_module


def _user(role_id: int = 1, user_id: int = 7):
    return SimpleNamespace(id=user_id, role_id=role_id, tenant_id=1)


def test_non_admin_cannot_create_creator_session():
    async def run():
        await BuildService(None).create_session(_user(), kind="creator")

    with pytest.raises(HTTPException) as exc:
        asyncio.run(run())
    assert exc.value.status_code == 403


def test_create_session_route_rejects_creator_for_non_admin():
    called = False

    class _Service:
        async def create_session(self, *_args, **_kwargs):
            nonlocal called
            called = True
            raise AssertionError("非管理员请求不应到达 service")

    async def run():
        await build_session_create(
            SessionCreateIn(kind="creator"),
            user=_user(),
            service=_Service(),
        )

    with pytest.raises(HTTPException) as exc:
        asyncio.run(run())
    assert exc.value.status_code == 403
    assert called is False


def test_guarded_presets_drop_plugin_manager_tools():
    for preset in ("standard", "cordis"):
        block = guarded_preset_block(lock.runtime_dir(), preset)
        assert f"- id: preset-{preset}" in block
        assert "id: tool-plugin-manager" not in block
        assert "id: tool-plugin-market" not in block
        # 其它工具与 !!js 表达式必须原样保留，否则 preset 会少东西。
        assert "id: tool-bash" in block
        assert "!!js" in block


def test_session_overlay_pins_workspace_write_and_ask(tmp_path):
    from src.build.dsh import EngineSupervisor

    overlay = tmp_path / "overlay.yml"
    EngineSupervisor()._write_overlay(overlay, kind="build", control=False)
    text = overlay.read_text(encoding="utf-8")
    assert "- id: sandbox-policy" in text
    assert "mode: workspace-write" in text
    assert "- id: approval" in text
    assert "policy: ask" in text
    assert "DSH_PERMISSION_MODE" not in text
    # 外层已有 Seatbelt；内层 dsh-sandbox-exec 不能嵌套，bash 改用 bash-local。
    assert "- id: bash-sandbox\n  disabled: true" in text
    assert "name: '@deepseek-ai/dsh-bash-local'" in text
    # 选用 Ametrine out-of-tree web provider：跨源重定向按跳校验跟随。
    assert "- id: web" in text
    assert "fetchProvider: ametrine-http" in text
    # 控制探针只属于控制 runtime，不能出现在会话 overlay 里。
    assert "id: ametrine-control\n  disabled: true" in text


def test_sanitized_env_uses_allowlist_and_home_override(monkeypatch, tmp_path):
    leaked = {
        "GH_TOKEN": "gh",
        "AWS_SECRET_ACCESS_KEY": "aws",
        "DSH_PERMISSION_MODE": "danger-full-access",
        "SSH_AUTH_SOCK": "/tmp/agent.sock",
        "DB_PASSWORD": "pw",
        "MY_SERVICE_TOKEN": "tok",
        "POSTGRE_ADDR": "postgresql://x",
        "OPENAI_API_KEY": "sk-x",
    }
    for key, value in leaked.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("PATH", "/usr/bin")
    env = sanitized_env()
    for key in leaked:
        assert key not in env
    assert env["PATH"] == "/usr/bin"
    assert "DSH_HOME" not in env
    assert sanitized_env(home=tmp_path)["HOME"] == str(tmp_path)


def test_runtime_env_keeps_required_values_and_uses_user_home(monkeypatch, tmp_path):
    monkeypatch.setattr(lock, "user_build_home", lambda uid: tmp_path / "home" / f"u{uid}")
    monkeypatch.setattr(lock, "user_tmp", lambda uid: tmp_path / "tmp" / f"u{uid}")
    monkeypatch.setattr(lock, "user_dsh_home", lambda uid: tmp_path / "dsh" / f"u{uid}")
    monkeypatch.setenv("GH_TOKEN", "gh")
    monkeypatch.setenv("DSH_HOME", "/should-not-leak")
    grant = GatewayGrant(token="build-token", user_id=7, tenant_id=1, session_id="s1")
    env = EngineSupervisor()._runtime_env(grant, None, None)
    assert env["HOME"] == str(tmp_path / "home" / "u7")
    assert env["TMPDIR"] == str(tmp_path / "tmp" / "u7")
    assert env["AMETRINE_BUILD_TOKEN"] == "build-token"
    assert env["DSH_HOME"] == str(tmp_path / "dsh" / "u7")
    assert "PATH" in env
    assert "GH_TOKEN" not in env


def test_log_redaction_masks_db_password_and_secret_key():
    from src.middleware.logger import redact_text

    text = redact_text(
        "postgresql+asyncpg://user:preview@localhost:5432/ametrine "
        "SECRET_KEY=abcdef123 redis://:redispw@127.0.0.1:6379/0 "
        "DB_PASSWORD=dbpw XINFERENCE_ADMIN_PASSWORD=xipw "
        "PROVIDER_KEY_ENCRYPTION_KEY=enc-key"
    )
    assert "preview" not in text
    assert "abcdef123" not in text
    assert "redispw" not in text
    assert "dbpw" not in text
    assert "xipw" not in text
    assert "enc-key" not in text
    assert text.count("****") >= 6


def test_log_record_factory_redacts_handlers_added_after_import():
    import io
    import logging as logging_mod

    from src.middleware.logger import config_logger

    stream = io.StringIO()
    handler = logging_mod.StreamHandler(stream)
    handler.setFormatter(logging_mod.Formatter("%(message)s"))
    config_logger.addHandler(handler)
    try:
        config_logger.error("XINFERENCE_ADMIN_PASSWORD=leaked-value")
    finally:
        config_logger.removeHandler(handler)
    output = stream.getvalue()
    assert "leaked-value" not in output
    assert "****" in output


def test_env_and_log_are_owner_only():
    """验证启动副作用：import 时就该是 0600，而不是测试自己再 chmod 一次。"""
    import stat
    from pathlib import Path

    # 导入 logger 即触发 _secure_file(ENV_FILE) 与 FileHandler + _secure_file(LOG_FILE)。
    import src.middleware.logger  # noqa: F401
    from src.config import ENV_FILE, LOG_FILE

    for path in (ENV_FILE, LOG_FILE):
        assert stat.S_IMODE(Path(path).stat().st_mode) == 0o600


def test_resume_relies_on_overlay_sandbox_config():
    from src.build.dsh import DshRuntime

    calls: list[tuple[str, dict | None]] = []

    class _Runtime(DshRuntime):
        def __init__(self) -> None:  # noqa: D401 - 只测参数透传
            pass

        async def request(self, method, params=None, *, timeout=60.0):
            calls.append((method, params))
            return {}

    asyncio.run(_Runtime().resume("s1"))
    # macOS overlay 的 bash-local 没有内层 sandboxMode，permission-presets 不会激活；
    # 带 permissionMode 的 resume 会被 dsh 拒绝，权限由 overlay 的 sandbox-policy/approval 强制。
    assert calls == [("session/resume", {"sessionId": "s1"})]


def test_approval_payload_carries_real_tool_call_details():
    params = {
        "sessionId": "s1",
        "toolName": "bash",
        "callId": "call_1",
        "reason": "需要执行命令验证构建",
    }
    tool_call = {
        "callId": "call_1",
        "name": "bash",
        "arguments": '{"command": "npm test", "workdir": "/workspace"}',
    }
    payload = build_approval_payload(params, tool_call)
    details = payload["details"]
    assert details["call_id"] == "call_1"
    assert details["name"] == "bash"
    assert details["arguments"] == {"command": "npm test", "workdir": "/workspace"}
    assert details["requested_mode"] == "danger-full-access"
    assert "npm test" in details["summary"]

    write_call = {
        "callId": "call_2",
        "name": "write",
        "arguments": '{"file_path": "/workspace/src/a.ts", "content": "x"}',
    }
    write_details = build_approval_payload(
        {"sessionId": "s1", "toolName": "write", "callId": "call_2"}, write_call
    )["details"]
    assert write_details["arguments"]["file_path"] == "/workspace/src/a.ts"
    assert write_details["summary"] == "/workspace/src/a.ts"


def test_plugin_write_routes_require_confirm():
    async def run_install():
        await pc.install_bundle(
            pc.InstallIn(profile="active", spec="pkg@1.0"),
            user=_user(),
            supervisor=None,
            relation_db=None,
        )

    async def run_bundle_enabled():
        await pc.bundle_enabled(
            pc.EnabledIn(profile="active", name="x", enabled=True),
            user=_user(),
            supervisor=None,
        )

    async def run_remove():
        await pc.remove_bundle(
            pc.RemoveIn(profile="active", name="x"),
            user=_user(),
            supervisor=None,
        )

    async def run_update():
        await pc.update_bundle(
            pc.UpdateIn(profile="active", name="x", version="1.0"),
            user=_user(),
            supervisor=None,
        )

    async def run_rollback():
        await pc.rollback(
            pc.RollbackIn(snapshot_id="x"),
            user=_user(),
            supervisor=None,
        )

    async def run_indexes():
        await pc.market_indexes(
            pc.IndexesIn(indexes=["https://example.com/index.json"]),
            user=_user(),
        )

    for run in (
        run_install,
        run_bundle_enabled,
        run_remove,
        run_update,
        run_rollback,
        run_indexes,
    ):
        with pytest.raises(HTTPException) as exc:
            asyncio.run(run())
        assert exc.value.status_code == 422


def test_plugin_approved_builds_require_script_confirm():
    with pytest.raises(HTTPException) as exc:
        pc.validate_install_confirmation(True, ["some-bundle"], False)
    assert exc.value.status_code == 422
    pc.validate_install_confirmation(True, ["some-bundle"], True)


def test_plugin_install_audit_records_confirm(monkeypatch):
    captured: dict = {}

    async def fake_snapshot(profile, user, *, label="", stop_control=True):
        return {"id": "snapshot-1"}

    class _Control:
        async def call(self, *args, **kwargs):
            return {"application": "ok"}

    async def fake_audit(user, **kwargs):
        captured.update(kwargs)

    monkeypatch.setattr(pc, "snapshot_profile", fake_snapshot)
    monkeypatch.setattr(pc, "get_control", lambda supervisor: _Control())
    monkeypatch.setattr(pc, "audit_plugin_action", fake_audit)

    async def run():
        await pc.install_bundle(
            pc.InstallIn(profile="active", spec="pkg@1.0", confirm=True),
            user=_user(),
            supervisor=None,
            relation_db=None,
        )

    asyncio.run(run())
    assert captured["action"] == "install"
    assert captured["detail"]["confirm"] is True
    assert captured["detail"]["confirm_build_scripts"] is False


def test_period_usage_sql_counts_build_inference_usage_only():
    captured: dict = {}

    class _Result:
        def scalar_one_or_none(self):
            return 42

    class _Db:
        async def execute(self, stmt, params):
            captured["sql"] = stmt.text
            captured["params"] = params
            return _Result()

    used = asyncio.run(quota_module.period_usage(_Db(), 7, "day"))
    assert used == 42
    sql = captured["sql"]
    # Build 用量只有 inference_usage 这一个来源：直连 token 与 dsh turn 同路径。
    assert "inference_usage" in sql
    assert "JOIN build_session" not in sql
    assert "origin = 'build'" in sql
    assert "input_tokens" in sql and "output_tokens" in sql
    # 不能同时统计 build_event.assistant/message，否则同一事实被计两次。
    assert "build_event" not in sql
    assert captured["params"]["user_id"] == 7
    assert captured["params"]["part"] == "day"
    # 不限时间窗口也必须统计 Build
    assert "inference_usage" in quota_module._USAGE_ALL_SQL.text
    assert "origin = 'build'" in quota_module._USAGE_ALL_SQL.text
    assert "build_event" not in quota_module._USAGE_ALL_SQL.text
    by_user = quota_module._USAGE_BY_USER_SQL.text
    assert "origin = 'build'" in by_user
    assert "JOIN build_session" not in by_user


def test_build_quota_survives_session_deletion_and_chat_not_double_counted(monkeypatch):
    import uuid

    from sqlalchemy import text
    from sqlalchemy.engine import make_url
    from sqlalchemy.ext.asyncio import (async_sessionmaker,
                                        create_async_engine)

    from src.build import service as service_module
    from src.config import postgre_addr
    from src.models import (Base, BuildSession, BuildWorkspace, Conversation,
                            InferenceUsage, Message, Role, User)

    schema = f"test_build_quota_{uuid.uuid4().hex[:8]}"
    base = make_url(postgre_addr)
    admin_engine = create_async_engine(base, poolclass=None)
    engine = create_async_engine(
        base.set(database=base.database),
        connect_args={"server_settings": {"search_path": f"{schema},public"}},
    )
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async def _noop_record(**kwargs):
        return None

    monkeypatch.setattr(service_module.activity, "record", _noop_record)
    monkeypatch.setattr(lock, "remove_session_logs", lambda uid, sid: None)

    async def run():
        async with admin_engine.begin() as conn:
            await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
        try:
            async with engine.begin() as conn:
                await conn.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
                await conn.run_sync(
                    lambda sync_conn: Base.metadata.create_all(
                        sync_conn, checkfirst=False
                    )
                )
            async with session_factory() as db:
                db.add(Role(id=1, name="user"))
                await db.flush()
                user = User(
                    name=f"u-{uuid.uuid4().hex[:6]}",
                    password="x",
                    role_id=1,
                    is_active=True,
                    token_version=0,
                    daily_token_limit=150,
                    monthly_token_limit=150,
                )
                db.add(user)
                await db.flush()
                workspace = BuildWorkspace(
                    user_id=user.id, name="Build", path="/tmp/build-quota"
                )
                db.add(workspace)
                await db.flush()
                build_session = BuildSession(
                    workspace_id=workspace.id, user_id=user.id, title="quota"
                )
                db.add(build_session)
                await db.flush()
                conversation = Conversation(user_id=user.id, title="chat")
                db.add(conversation)
                await db.flush()
                # 聊天口径按 message 正文计：4 字符 ≈ 1 token。
                db.add(
                    Message(
                        conversation_id=conversation.id,
                        role="assistant",
                        content="abcd",
                    )
                )
                db.add_all(
                    [
                        InferenceUsage(
                            request_id="build-1",
                            user_id=user.id,
                            conversation_id=str(build_session.id),
                            origin="build",
                            role="llm",
                            model="m",
                            input_tokens=100,
                            output_tokens=50,
                            usage_source="reported",
                            status="ok",
                        ),
                        # 聊天自身的 inference_usage 不能与 message 重复计入。
                        InferenceUsage(
                            request_id="chat-1",
                            user_id=user.id,
                            conversation_id=str(conversation.id),
                            origin="chat",
                            role="llm",
                            model="m",
                            input_tokens=900,
                            output_tokens=99,
                            usage_source="reported",
                            status="ok",
                        ),
                    ]
                )
                await db.commit()
                uid = user.id
                sid = build_session.id

                before = {
                    part: await quota_module.period_usage(db, uid, part)
                    for part in ("day", "month", "all")
                }
                before_by_user = {
                    part: (await quota_module.usage_by_user(db, part)).get(uid, 0)
                    for part in ("day", "month", "all")
                }
                assert before == {"day": 151, "month": 151, "all": 151}
                assert before_by_user == before

                await BuildService(db).delete_session(user, str(sid))
                assert await db.get(BuildSession, sid) is None

                after = {
                    part: await quota_module.period_usage(db, uid, part)
                    for part in ("day", "month", "all")
                }
                after_by_user = {
                    part: (await quota_module.usage_by_user(db, part)).get(uid, 0)
                    for part in ("day", "month", "all")
                }
                assert after == before
                assert after_by_user == before_by_user

                with pytest.raises(HTTPException) as exc:
                    await quota_module.enforce_user_quota(db, user)
                assert exc.value.status_code == 429
        finally:
            await engine.dispose()
            async with admin_engine.begin() as conn:
                await conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            await admin_engine.dispose()

    asyncio.run(run())


def test_enforce_user_quota_429_and_admin_exempt(monkeypatch):
    async def fake_usage(db, user_id, part):
        return {("day",): 1000, ("month",): 500}.get((part,), 0)

    monkeypatch.setattr(quota_module, "period_usage", fake_usage)
    user = SimpleNamespace(
        id=7, role_id=1, daily_token_limit=1000, monthly_token_limit=500
    )
    with pytest.raises(HTTPException) as exc:
        asyncio.run(quota_module.enforce_user_quota(None, user))
    assert exc.value.status_code == 429

    monthly_only = SimpleNamespace(
        id=7, role_id=1, daily_token_limit=None, monthly_token_limit=500
    )
    with pytest.raises(HTTPException) as exc:
        asyncio.run(quota_module.enforce_user_quota(None, monthly_only))
    assert exc.value.status_code == 429

    admin = SimpleNamespace(
        id=7, role_id=3, daily_token_limit=1000, monthly_token_limit=500
    )
    asyncio.run(quota_module.enforce_user_quota(None, admin))


def test_build_concurrency_limit_and_admin_exemption(monkeypatch):
    monkeypatch.delenv("AMETRINE_BUILD_MAX_ACTIVE_RUNS", raising=False)
    assert max_active_runs() == 2
    user = SimpleNamespace(id=7, role_id=1)
    enforce_active_run_limit(user, 1)
    with pytest.raises(HTTPException) as exc:
        enforce_active_run_limit(user, 2)
    assert exc.value.status_code == 429

    admin = SimpleNamespace(id=8, role_id=3)
    enforce_active_run_limit(admin, 99)

    monkeypatch.setenv("AMETRINE_BUILD_MAX_ACTIVE_RUNS", "1")
    assert max_active_runs() == 1
    with pytest.raises(HTTPException):
        enforce_active_run_limit(user, 1)


def test_build_message_route_quota_gate(monkeypatch):
    started: list[str] = []

    class _Service:
        relation_db = None

        async def get_session(self, user, session_id):
            return SimpleNamespace(id=session_id)

    class _Supervisor:
        async def start_turn(self, user, session_id, text, attachments=None, *, mode="queue"):
            started.append(session_id)
            return {"run_id": "r", "session_id": session_id, "mode": mode}

    body = build_controller.PromptIn(text="hi")

    async def deny_quota(db, user):
        raise HTTPException(status_code=429, detail="配额耗尽")

    monkeypatch.setattr(build_controller, "enforce_user_quota", deny_quota)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            build_controller.build_session_message(
                "s1", body, user=_user(), service=_Service(), supervisor=_Supervisor()
            )
        )
    assert exc.value.status_code == 429
    assert started == []

    async def allow_quota(db, user):
        return None

    monkeypatch.setattr(build_controller, "enforce_user_quota", allow_quota)
    result = asyncio.run(
        build_controller.build_session_message(
            "s1", body, user=_user(), service=_Service(), supervisor=_Supervisor()
        )
    )
    assert result["session_id"] == "s1"
    assert started == ["s1"]


def test_gateway_quota_exhausted_returns_429(monkeypatch):
    fake_user = SimpleNamespace(id=7, role_id=1, is_active=True)

    class _Session:
        async def get(self, model, uid):
            return fake_user

    class _Ctx:
        async def __aenter__(self):
            return _Session()

        async def __aexit__(self, *args):
            return False

    monkeypatch.setattr(gateway_module, "async_session", lambda: _Ctx())

    async def quota_boom(db, user):
        raise HTTPException(status_code=429, detail="今日 token 用量已达上限")

    monkeypatch.setattr(gateway_module, "enforce_user_quota", quota_boom)
    user, response = asyncio.run(gateway_module._authorize_user(7))
    assert user is None
    assert response.status_code == 429
    assert b"rate_limit_error" in response.body

    fake_user.is_active = False
    user, response = asyncio.run(gateway_module._authorize_user(7))
    assert user is None
    assert response.status_code == 403


def test_start_turn_reserves_session_and_cancel_cleans_up(monkeypatch, tmp_path):
    import uuid

    from src.build import dsh as dsh_module
    from src.build.dsh import EngineSupervisor
    from src.build.gateway import grant_for
    from src.models import BuildSession, BuildWorkspace

    sid = "44444444-4444-4444-4444-444444444444"
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.setattr(lock, "runtimes_root", lambda: tmp_path / "runtimes")
    monkeypatch.setattr(lock, "migrate_legacy_sessions", lambda uid: 0)
    monkeypatch.setattr(lock, "user_build_home", lambda uid: tmp_path / "home" / f"u{uid}")
    monkeypatch.setattr(lock, "user_tmp", lambda uid: tmp_path / "home" / f"u{uid}" / "tmp")
    monkeypatch.setattr(lock, "user_dsh_home", lambda uid: tmp_path / "dsh" / f"u{uid}")

    class _Db:
        async def get(self, model, key):
            if model is BuildWorkspace:
                return SimpleNamespace(path=str(workspace))
            if model is BuildSession:
                return SimpleNamespace(meta={})
            return None

        async def commit(self):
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
                id=sid, workspace_id="w", kind="build", meta={}
            )

        async def begin_run(self, user, session, prompt, attachments=None):
            return SimpleNamespace(id=uuid.uuid4())

        async def create_input(self, session_id, **kwargs):
            return SimpleNamespace(id=uuid.uuid4())

        async def finish_run(self, *args, **kwargs):
            return None

        async def cancel_interactions(self, *args, **kwargs):
            return None

        async def cancel_pending_inputs(self, *args, **kwargs):
            return 0

        async def append_event(self, *args, **kwargs):
            return None

    async def _noop_activity(**kwargs):
        return None

    class _Proc:
        def __init__(self):
            self.returncode = None

    class _Runtime:
        created: list = []

        def __init__(self, **kwargs):
            self.proc = None
            self.killed = False
            self.grant = kwargs["grant"]
            self.prompt_started = asyncio.Event()
            self.release = asyncio.Event()
            _Runtime.created.append(self)

        async def start(self):
            self.proc = _Proc()

        async def initialize(self):
            return None

        async def resume(self, *args):
            return None

        async def prompt(self, *args, **kwargs):
            self.prompt_started.set()
            await self.release.wait()

        async def wait_idle(self, *args, **kwargs):
            await asyncio.Event().wait()

        async def kill(self):
            self.killed = True
            if self.proc is not None:
                self.proc.returncode = 0
            dsh_module.revoke_grant(self.grant.token)

    monkeypatch.setattr(dsh_module, "async_session", lambda: _Ctx())
    monkeypatch.setattr(dsh_module, "BuildService", _Service)
    monkeypatch.setattr(dsh_module.activity, "record", _noop_activity)
    monkeypatch.setattr(dsh_module, "DshRuntime", _Runtime)

    supervisor = EngineSupervisor()

    async def fake_ensure_profiles():
        return None

    monkeypatch.setattr(supervisor, "ensure_profiles", fake_ensure_profiles)
    user = _user(user_id=7)

    async def run():
        first = asyncio.create_task(supervisor.start_turn(user, sid, "hello"))
        while not _Runtime.created or not _Runtime.created[0].prompt_started.is_set():
            await asyncio.sleep(0.01)
        queued = await supervisor.start_turn(user, sid, "again")
        assert queued["queued"] is True
        assert queued["mode"] == "queue"
        assert queued["session_id"] == sid
        assert len(_Runtime.created) == 1
        _Runtime.created[0].release.set()
        result = await first
        assert result["session_id"] == sid
        assert len(supervisor._entries) == 1
        runtime = _Runtime.created[0]
        assert grant_for(runtime.grant.token) is not None
        await supervisor.cancel_session(user, sid)
        assert runtime.killed is True
        assert supervisor._entries == {}
        assert supervisor._starting == set()
        assert grant_for(runtime.grant.token) is None

    asyncio.run(run())


def test_delete_session_removes_dsh_logs_but_keeps_workspace(monkeypatch, tmp_path):
    import uuid

    home = tmp_path / "dsh-home"
    monkeypatch.setattr(lock, "home", lambda: home)
    monkeypatch.setattr(lock, "workspaces_root", lambda: tmp_path / "workspaces")
    user = _user(user_id=7)
    workspace = tmp_path / "workspaces" / "u7" / "default"
    workspace.mkdir(parents=True)
    artifact = workspace / "result.txt"
    artifact.write_text("keep", encoding="utf-8")

    sid = uuid.uuid4()
    project = lock.user_dsh_home(7) / "sessions" / "proj" / str(sid)
    project.mkdir(parents=True)
    (project / "session.v4.jsonl.zstd").write_text("log", encoding="utf-8")

    class _Db:
        def __init__(self):
            self.deleted = None

        async def get(self, model, key):
            from src.models import BuildSession

            if model is BuildSession:
                return SimpleNamespace(id=sid, user_id=7, title="t")
            return None

        async def delete(self, row):
            self.deleted = row

        async def commit(self):
            return None

    async def _noop_record(**kwargs):
        return None

    from src.build import service as service_module

    monkeypatch.setattr(service_module.activity, "record", _noop_record)
    db = _Db()
    asyncio.run(BuildService(db).delete_session(user, str(sid)))
    assert db.deleted is not None
    assert not project.exists()
    assert artifact.read_text(encoding="utf-8") == "keep"


def test_build_status_hides_active_runtimes_for_non_admin():
    class _Supervisor:
        async def status(self):
            return {
                "ready": True,
                "active_runtimes": ["44444444-4444-4444-4444-444444444444"],
                "runtime": "/x",
            }

    data = asyncio.run(build_controller.build_status(_user(role_id=1), _Supervisor()))
    assert "active_runtimes" not in data
    assert "runtime" not in data
    admin_data = asyncio.run(build_controller.build_status(_user(role_id=3), _Supervisor()))
    assert admin_data["active_runtimes"] == ["44444444-4444-4444-4444-444444444444"]


def test_build_context_rejects_inactive_account(monkeypatch):
    from src.build import gateway as gw

    request = SimpleNamespace(headers={"authorization": "Bearer tok"})

    class _Db:
        async def get(self, model, uid):
            return SimpleNamespace(id=7, name="n", is_active=False)

    monkeypatch.setattr(
        gw,
        "grant_for",
        lambda token: GatewayGrant(
            token="tok", user_id=7, tenant_id=1, session_id="s1"
        ),
    )
    with pytest.raises(HTTPException) as exc:
        asyncio.run(build_controller.build_context(request, "all", _Db()))
    assert exc.value.status_code == 403


def test_market_url_validation_blocks_private_and_accepts_public(monkeypatch, tmp_path):
    for bad in (
        "http://127.0.0.1/index.json",
        "http://localhost/index.json",
        "http://10.0.0.12/index.json",
        "http://192.168.1.4/index.json",
        "http://169.254.169.254/latest",
        "http://[::1]/index.json",
        "http://foo.local/index.json",
        "http://metadata.google.internal/x",
        "file:///etc/passwd",
        "git+file:///tmp/repo",
    ):
        with pytest.raises(HTTPException) as exc:
            control_module.validate_market_url(bad)
        assert exc.value.status_code == 422, bad

    assert (
        control_module.validate_market_url("https://93.184.216.34/index.json")
        == "https://93.184.216.34/index.json"
    )
    assert control_module.validate_market_url(
        "git+https://93.184.216.34/index.json"
    ).startswith("git+https://")

    # 非法 URL 在写文件/审计之前就被拒绝
    with pytest.raises(HTTPException) as exc:
        asyncio.run(control_module.set_market_indexes(["http://10.0.0.1/x"], _user()))
    assert exc.value.status_code == 422

    # 合法操作成功并写审计
    monkeypatch.setattr(lock, "market_file", lambda: tmp_path / "market.json")
    captured: dict = {}

    class _Control:
        async def stop(self):
            return None

    class _Db:
        def add(self, row):
            captured["row"] = row

        async def commit(self):
            return None

    class _Ctx:
        async def __aenter__(self):
            return _Db()

        async def __aexit__(self, *args):
            return False

    async def _noop_record(**kwargs):
        return None

    monkeypatch.setattr(control_module, "get_control", lambda: _Control())
    monkeypatch.setattr(control_module, "async_session", lambda: _Ctx())
    monkeypatch.setattr(control_module.activity, "record", _noop_record)
    urls = asyncio.run(
        control_module.set_market_indexes(["https://93.184.216.34/index.json"], _user())
    )
    assert urls == ["https://93.184.216.34/index.json"]
    assert captured["row"].detail["confirm"] is True
    assert "93.184.216.34" in (tmp_path / "market.json").read_text(encoding="utf-8")


def test_update_bundle_rejects_path_escape_400(monkeypatch, tmp_path):
    import uuid

    from src.models import BuildSession, BuildWorkspace

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    sid = uuid.uuid4()

    class _Db:
        async def get(self, model, key):
            if model is BuildSession:
                return SimpleNamespace(id=sid, user_id=7, workspace_id=uuid.uuid4())
            if model is BuildWorkspace:
                return SimpleNamespace(path=str(workspace))
            return None

    body = pc.UpdateIn(
        profile="active",
        name="pkg",
        version="1.0.0",
        spec="../escape",
        session_id=str(sid),
        confirm=True,
    )
    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            pc.update_bundle(
                body, user=_user(), supervisor=None, relation_db=_Db()
            )
        )
    assert exc.value.status_code == 400

    inside = pc.resolve_workspace_candidate(workspace, "./subdir/pkg")
    assert inside == (workspace / "subdir" / "pkg").resolve()


def test_rollback_rejects_tampered_snapshot_409(monkeypatch, tmp_path):
    import uuid

    snaps = tmp_path / "snapshots"
    monkeypatch.setattr(lock, "snapshots_root", lambda: snaps)
    profile_dir = snaps / "ametrine-build" / "snap1"
    profile_dir.mkdir(parents=True)
    package = profile_dir / "package.json"
    package.write_text('{"name":"snap"}\n', encoding="utf-8")
    files: dict = {
        name: {"missing": True} for name in control_module.PROFILE_FILES
    }
    files["package.json"] = {
        "sha256": control_module._hash_file(package),
        "size": package.stat().st_size,
    }
    # 未篡改时通过校验
    control_module.verify_snapshot_files(profile_dir, files)
    # 篡改内容后回滚必须 409
    package.write_text('{"name":"tampered"}\n', encoding="utf-8")
    with pytest.raises(HTTPException) as exc:
        control_module.verify_snapshot_files(profile_dir, files)
    assert exc.value.status_code == 409

    row = SimpleNamespace(
        id=uuid.uuid4(),
        profile="ametrine-build",
        path=str(profile_dir),
        files=files,
        meta={"key": "active"},
    )

    class _Db:
        async def get(self, model, key):
            return row

    class _Ctx:
        async def __aenter__(self):
            return _Db()

        async def __aexit__(self, *args):
            return False

    monkeypatch.setattr(control_module, "async_session", lambda: _Ctx())
    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            control_module.rollback_profile(str(row.id), _user())
        )
    assert exc.value.status_code == 409


def test_approval_payload_without_tool_call_has_no_details():
    payload = build_approval_payload(
        {"sessionId": "s1", "toolName": "bash", "callId": "missing"}, None
    )
    assert "details" not in payload
    assert payload["callId"] == "missing"


def _sandbox_policy(tmp_path):
    workspace = tmp_path / "workspace"
    dsh_home = tmp_path / "dsh-home"
    build_home = tmp_path / "build-home"
    tmp_dir = build_home / "tmp"
    for path in (workspace, dsh_home, build_home, tmp_dir):
        path.mkdir(parents=True, exist_ok=True)
    return runtime_sandbox.SandboxPolicy(
        user_id=1,
        workspace=workspace,
        dsh_home=dsh_home,
        build_home=build_home,
        tmp_dir=tmp_dir,
        runtime_dir=lock.runtime_dir().resolve(),
        bundle_dir=lock.bundle_dir().resolve(),
        repo_root=lock.ROOT.resolve(),
        gateway_url="http://127.0.0.1:3000/api/build/gateway/v1",
        user_home=tmp_path / "host-home",
        global_profiles=(lock.home() / "profiles").resolve(),
        node_prefix=None,
    )


def test_seatbelt_profile_denies_home_repo_and_limits_network(tmp_path):
    policy = _sandbox_policy(tmp_path)
    profile = runtime_sandbox.seatbelt_profile(policy)
    assert "(deny default)" in profile
    assert f'(deny file-read* (subpath "{policy.user_home}"))' in profile
    assert f'(deny file-read* (subpath "{policy.repo_root}"))' in profile
    assert "(allow file-read* " in profile
    assert f'(subpath "{policy.workspace}")' in profile
    assert "(allow file-write* " in profile
    write_line = next(line for line in profile.splitlines() if line.startswith("(allow file-write*"))
    assert f'(subpath "{policy.workspace}")' in write_line
    # Seatbelt 只接受 localhost/* 作为远端 host
    assert '(allow network-outbound (remote ip "localhost:3000"))' in profile
    assert "127.0.0.1:3000" not in profile


def test_seatbelt_profile_allows_only_current_session_overlay_dir(tmp_path):
    policy = _sandbox_policy(tmp_path)
    overlay_dir = tmp_path / "overlay-session-a"
    overlay_dir.mkdir()
    other_overlay_dir = tmp_path / "overlay-session-b"
    other_overlay_dir.mkdir()
    policy_with_overlay = runtime_sandbox.SandboxPolicy(
        user_id=policy.user_id,
        workspace=policy.workspace,
        dsh_home=policy.dsh_home,
        build_home=policy.build_home,
        tmp_dir=policy.tmp_dir,
        runtime_dir=policy.runtime_dir,
        bundle_dir=policy.bundle_dir,
        repo_root=policy.repo_root,
        gateway_url=policy.gateway_url,
        user_home=policy.user_home,
        global_profiles=policy.global_profiles,
        overlay_dir=overlay_dir,
        node_prefix=policy.node_prefix,
    )
    profile = runtime_sandbox.seatbelt_profile(policy_with_overlay)
    read_line = next(line for line in profile.splitlines() if line.startswith("(allow file-read* "))
    assert f'(subpath "{overlay_dir.resolve()}")' in read_line
    assert str(other_overlay_dir.resolve()) not in read_line
    # 没有 overlay_dir 时不应把整个 runtime 根放行
    plain = runtime_sandbox.seatbelt_profile(policy)
    assert str(lock.runtimes_root().resolve()) not in plain


def test_linux_build_fails_closed_with_explicit_reason(monkeypatch, tmp_path):
    monkeypatch.setattr(runtime_sandbox, "platform_kind", lambda: "linux-unsupported")
    with pytest.raises(RuntimeError) as exc:
        runtime_sandbox.wrap_command(["dsh"], _sandbox_policy(tmp_path))
    assert "Linux" in str(exc.value)
    assert "暂不支持" in str(exc.value)
    with pytest.raises(RuntimeError) as exc2:
        runtime_sandbox.verify_startup()
    assert "暂不支持" in str(exc2.value)


def test_wrap_command_fails_closed_without_platform_sandbox(monkeypatch, tmp_path):
    monkeypatch.setattr(runtime_sandbox, "platform_kind", lambda: "unavailable")
    with pytest.raises(RuntimeError) as exc:
        runtime_sandbox.wrap_command(["dsh"], _sandbox_policy(tmp_path))
    assert "拒绝" in str(exc.value)


def test_ensure_profiles_refuses_when_startup_probe_fails(monkeypatch, tmp_path):
    monkeypatch.setattr(
        runtime_sandbox,
        "verify_startup",
        lambda: (_ for _ in ()).throw(RuntimeError("probe failed")),
    )
    supervisor = EngineSupervisor()

    async def run():
        await supervisor.ensure_profiles()

    with pytest.raises(RuntimeError, match="probe failed"):
        asyncio.run(run())
    assert supervisor._profiles_ready is False
    assert "probe failed" in (supervisor._profile_error or "")


def test_scan_workspace_skips_symlink_to_outside(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / ".env").write_text("SECRET=1\n", encoding="utf-8")
    (outside / "leak.md").write_text("# leak\n", encoding="utf-8")
    (workspace / ".env").symlink_to(outside / ".env")
    (workspace / "linked-dir").symlink_to(outside, target_is_directory=True)
    (workspace / "real.md").write_text("# hi\n", encoding="utf-8")

    found = {item["path"] for item in _scan_workspace(workspace)}
    assert found == {"real.md"}


def test_creator_guide_does_not_write_through_symlink(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside = tmp_path / "outside.md"
    outside.write_text("EXTERNAL", encoding="utf-8")
    guide = workspace / "AMETRINE_PLUGIN_GUIDE.md"
    guide.symlink_to(outside)

    BuildService._write_creator_guide(workspace)

    assert outside.read_text(encoding="utf-8") == "EXTERNAL"
    assert not guide.is_symlink()
    assert "Ametrine 插件工坊" in guide.read_text(encoding="utf-8")

    # 悬空软链同样不能被跟随创建外部文件
    dangling_target = tmp_path / "should_not_exist.md"
    guide.unlink()
    guide.symlink_to(dangling_target)
    BuildService._write_creator_guide(workspace)
    assert not dangling_target.exists()
    assert not guide.is_symlink()


def test_project_key_matches_dsh_session_dir_name():
    assert (
        lock.project_key("/Users/thawn/.ametrine/build/workspaces/u1/default")
        == "--Users-thawn-.ametrine-build-workspaces-u1-default--"
    )
    assert lock.encode_segment("38419bba-5ef9-4139-a840-8ecaae111083") == (
        "38419bba-5ef9-4139-a840-8ecaae111083"
    )
    assert lock.encode_segment("..") == "~002E~002E"


def test_user_dsh_home_isolates_sessions_and_links_profiles(monkeypatch, tmp_path):
    home = tmp_path / "dsh-home"
    ws_root = tmp_path / "workspaces"
    global_profile = home / "profiles" / "ametrine-build"
    global_profile.mkdir(parents=True)
    (global_profile / "package.json").write_text('{"name":"p"}\n', encoding="utf-8")
    (global_profile / "cordis.patch.yml").write_text("[]\n", encoding="utf-8")
    (global_profile / "node_modules").mkdir()
    (global_profile / "cordis.yml").write_text("GLOBAL\n", encoding="utf-8")
    monkeypatch.setattr(lock, "home", lambda: home)
    monkeypatch.setattr(lock, "workspaces_root", lambda: ws_root)

    u1 = lock.user_dsh_home(1)
    u2 = lock.user_dsh_home(2)
    assert u1 == home / "users" / "u1"
    assert u2 == home / "users" / "u2"
    assert u1 != u2
    for user_home in (u1, u2):
        profile = user_home / "profiles" / "ametrine-build"
        assert profile.is_dir()
        # 元数据是每用户副本，node_modules 指向全局，cordis.yml 是本地可写文件
        assert (profile / "package.json").read_text(encoding="utf-8") == '{"name":"p"}\n'
        assert not (profile / "package.json").is_symlink()
        assert (profile / "node_modules").is_symlink()
        assert (profile / "node_modules").resolve() == (global_profile / "node_modules").resolve()
        assert (profile / "cordis.yml").is_file()
        assert not (profile / "cordis.yml").is_symlink()
    # boot 覆写本地 cordis.yml 不影响全局
    (u1 / "profiles" / "ametrine-build" / "cordis.yml").write_text("[]\n", encoding="utf-8")
    assert (global_profile / "cordis.yml").read_text(encoding="utf-8") == "GLOBAL\n"


def test_legacy_sessions_migrate_into_user_dsh_home(monkeypatch, tmp_path):
    home = tmp_path / "dsh-home"
    ws_root = tmp_path / "workspaces"
    (home / "profiles").mkdir(parents=True)
    monkeypatch.setattr(lock, "home", lambda: home)
    monkeypatch.setattr(lock, "workspaces_root", lambda: ws_root)

    workspace = ws_root / "u1" / "default"
    key = lock.project_key(workspace)
    sid = "11111111-1111-1111-1111-111111111111"
    legacy = home / "sessions" / key / sid
    legacy.mkdir(parents=True)
    (legacy / "session.v4.jsonl.zstd").write_text("blob", encoding="utf-8")
    # 另一个用户的会话不能被搬进 u1
    other_key = lock.project_key(ws_root / "u2" / "default")
    other_sid = "22222222-2222-2222-2222-222222222222"
    other_legacy = home / "sessions" / other_key / other_sid
    other_legacy.mkdir(parents=True)
    (other_legacy / "session.v4.jsonl.zstd").write_text("other", encoding="utf-8")

    assert lock.migrate_legacy_sessions(1) == 1
    target = lock.user_dsh_home(1) / "sessions" / key / sid
    assert (target / "session.v4.jsonl.zstd").read_text(encoding="utf-8") == "blob"
    assert not legacy.exists()
    assert other_legacy.exists()
    # 幂等
    assert lock.migrate_legacy_sessions(1) == 0
    assert (target / "session.v4.jsonl.zstd").exists()


def _probe_policy(tmp_path, user_id: int):
    base = tmp_path / "host-home"
    workspace = base / "build" / "workspaces" / f"u{user_id}" / "default"
    dsh_home = base / "dsh-homes" / f"u{user_id}"
    build_home = base / "build-homes" / f"u{user_id}"
    tmp_dir = build_home / "tmp"
    for path in (workspace, dsh_home, build_home, tmp_dir):
        path.mkdir(parents=True, exist_ok=True)
    return workspace, dsh_home, build_home, tmp_dir


def test_other_user_sessions_and_attachments_are_unreadable(tmp_path):
    if runtime_sandbox.platform_kind() == "unavailable":
        pytest.skip("no OS sandbox on this platform")
    ws_a, dsh_a, bh_a, tmp_a = _probe_policy(tmp_path, 1)
    _, dsh_b, _, _ = _probe_policy(tmp_path, 2)
    sid_b = "33333333-3333-3333-3333-333333333333"
    session_b = dsh_b / "sessions" / "proj" / sid_b / "session.v4.jsonl.zstd"
    attachment_b = dsh_b / "attachments" / "abc" / "blob"
    for path in (session_b, attachment_b):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("secret", encoding="utf-8")
    marker_a = dsh_a / "marker.txt"
    marker_a.write_text("mine", encoding="utf-8")

    from src.build import lock as lock_mod

    with runtime_sandbox._probe_gateway() as (gateway_url, chat_url):
        policy = runtime_sandbox.SandboxPolicy(
            user_id=1,
            workspace=ws_a,
            dsh_home=dsh_a,
            build_home=bh_a,
            tmp_dir=tmp_a,
            runtime_dir=lock_mod.runtime_dir().resolve(),
            bundle_dir=lock_mod.bundle_dir().resolve(),
            repo_root=lock_mod.ROOT.resolve(),
            gateway_url=gateway_url,
            user_home=(tmp_path / "host-home").resolve(),
            global_profiles=(lock_mod.home() / "profiles").resolve(),
            node_prefix=runtime_sandbox._node_prefix(),
        )
        result = runtime_sandbox.run_probe(
            policy,
            allowed_reads=[marker_a],
            denied_reads=[session_b, attachment_b],
            gateway_mode="http",
            gateway_token="probe",
            gateway_url=f"{gateway_url}/models",
            gateway_chat_url=chat_url,
        )
    assert result["ok"] is True, result
    checks = result["checks"]
    assert checks[f"read:{marker_a}"]["ok"] is True
    assert checks[f"deny-read:{session_b}"]["ok"] is True
    assert checks[f"deny-read:{attachment_b}"]["ok"] is True


def test_gateway_concurrency_gate_limits_third_route_and_admin_is_exempt(monkeypatch):
    monkeypatch.setenv("AMETRINE_BUILD_GATEWAY_MAX_CONCURRENCY", "2")
    monkeypatch.setenv("AMETRINE_BUILD_GATEWAY_RATE_PER_MIN", "1000")
    gateway_module._GATE.reset()
    regular = _user(role_id=1, user_id=11)
    admin = _user(role_id=3, user_id=12)
    try:
        assert gateway_module.gateway_gate_acquire(regular) is None
        assert gateway_module.gateway_gate_acquire(regular) is None
        blocked = gateway_module.gateway_gate_acquire(regular)
        assert blocked is not None and blocked.status_code == 429
        assert b"rate_limit_error" in blocked.body
        # 管理员不受并发闸门影响（沿用配额的管理员豁免语义）
        assert gateway_module.gateway_gate_acquire(admin) is None
        gateway_module.gateway_gate_release(regular)
        assert gateway_module.gateway_gate_acquire(regular) is None
    finally:
        gateway_module._GATE.reset()


def test_gateway_rate_gate_rejects_burst(monkeypatch):
    monkeypatch.setenv("AMETRINE_BUILD_GATEWAY_MAX_CONCURRENCY", "10")
    monkeypatch.setenv("AMETRINE_BUILD_GATEWAY_RATE_PER_MIN", "1")
    gateway_module._GATE.reset()
    regular = _user(role_id=1, user_id=13)
    try:
        assert gateway_module.gateway_gate_acquire(regular) is None
        gateway_module.gateway_gate_release(regular)
        blocked = gateway_module.gateway_gate_acquire(regular)
        assert blocked is not None and blocked.status_code == 429
        assert b"rate_limit_error" in blocked.body
    finally:
        gateway_module._GATE.reset()


def test_gateway_direct_requests_grow_quota_and_finally_429(monkeypatch):
    import time

    from src.inference import usage as inference_usage
    from src.inference.bindings import BindingSpec

    ledger: list[dict] = []

    async def fake_write_records(db, records):
        ledger.extend(records)
        return len(records)

    class _Db:
        async def get(self, model, uid):
            return SimpleNamespace(id=7, role_id=1, is_active=True)

    class _Ctx:
        async def __aenter__(self):
            return _Db()

        async def __aexit__(self, *args):
            return False

    monkeypatch.setattr(gateway_module, "async_session", lambda: _Ctx())
    monkeypatch.setattr(inference_usage, "write_records", fake_write_records)
    limit = 100

    async def quota_from_ledger(db, user):
        used = sum(
            (row.get("input_tokens") or 0) + (row.get("output_tokens") or 0)
            for row in ledger
            if row.get("role") == "llm"
        )
        if used >= limit:
            raise HTTPException(status_code=429, detail="今日 token 用量已达上限")

    monkeypatch.setattr(gateway_module, "enforce_user_quota", quota_from_ledger)
    spec = BindingSpec(role="llm", model="bound", provider_kind="openai")

    async def run():
        with inference_usage.scope(user_id=7, conversation_id="s1"):
            for attempt in range(10):
                _user_row, error = await gateway_module._authorize_user(7)
                if error is not None:
                    assert error.status_code == 429
                    return attempt
                await gateway_module._usage_record(
                    spec,
                    {"prompt_tokens": 40, "completion_tokens": 20},
                    time.monotonic(),
                    payload={"messages": [{"role": "user", "content": "hi"}]},
                    completion_text="ok",
                )
        return None

    denied_at = asyncio.run(run())
    # 每次 60 token；第 1、2 次成功（120 ≥ 100），第 3 次请求被 429。
    assert denied_at == 2
    assert len(ledger) == 2
    assert all(row["role"] == "llm" for row in ledger)
    assert all(row["conversation_id"] == "s1" for row in ledger)


def test_gateway_estimates_usage_when_provider_returns_none(monkeypatch):
    import time

    from src.inference import usage as inference_usage
    from src.inference.bindings import BindingSpec

    ledger: list[dict] = []

    async def fake_write_records(db, records):
        ledger.extend(records)
        return len(records)

    class _Ctx:
        async def __aenter__(self):
            return object()

        async def __aexit__(self, *args):
            return False

    monkeypatch.setattr(gateway_module, "async_session", lambda: _Ctx())
    monkeypatch.setattr(inference_usage, "write_records", fake_write_records)
    spec = BindingSpec(role="llm", model="bound", provider_kind="openai")

    async def run():
        with inference_usage.scope(user_id=7, conversation_id="s1"):
            await gateway_module._usage_record(
                spec,
                None,
                time.monotonic(),
                payload={"messages": [{"role": "user", "content": "x" * 400}]},
                completion_text="y" * 400,
            )

    asyncio.run(run())
    assert len(ledger) == 1
    row = ledger[0]
    assert row["origin"] == "build"
    assert row["usage_source"] == "estimated"
    assert row["input_tokens"] and row["input_tokens"] > 0
    assert row["output_tokens"] and row["output_tokens"] > 0


class _RowLockDb:
    """模拟 Postgres 用户行锁：execute 拿锁，commit/rollback 释放。"""

    def __init__(self, active_runs: int = 0) -> None:
        self._lock = asyncio.Lock()
        self.active_runs = active_runs
        self.pending = None
        self.commits = 0
        self.rollbacks = 0

    async def execute(self, stmt):
        await self._lock.acquire()
        return SimpleNamespace()

    async def scalar(self, stmt):
        return self.active_runs

    def add(self, row):
        self.pending = row

    async def commit(self):
        if self.pending is not None:
            self.active_runs += 1
            self.pending = None
        self.commits += 1
        if self._lock.locked():
            self._lock.release()

    async def rollback(self):
        self.pending = None
        self.rollbacks += 1
        if self._lock.locked():
            self._lock.release()

    async def refresh(self, row):
        return None


def test_reserve_run_is_atomic_across_sessions_default_two(monkeypatch):
    import uuid

    monkeypatch.delenv("AMETRINE_BUILD_MAX_ACTIVE_RUNS", raising=False)
    db = _RowLockDb()
    service = BuildService(db)
    user = _user(role_id=1, user_id=7)

    async def attempt(index: int):
        session = SimpleNamespace(id=uuid.uuid4(), status="idle", meta={})
        try:
            await service.reserve_run(user, session, f"p{index}")
            return "ok"
        except HTTPException as exc:
            return exc.status_code

    async def run():
        return await asyncio.gather(*(attempt(i) for i in range(5)))

    outcomes = asyncio.run(run())
    assert outcomes.count("ok") == 2
    assert outcomes.count(429) == 3
    assert db.active_runs == 2


def test_reserve_run_admin_is_exempt_from_active_limit(monkeypatch):
    import uuid

    monkeypatch.setenv("AMETRINE_BUILD_MAX_ACTIVE_RUNS", "1")
    db = _RowLockDb(active_runs=5)
    service = BuildService(db)
    admin = _user(role_id=3, user_id=8)
    session = SimpleNamespace(id=uuid.uuid4(), status="idle", meta={})

    asyncio.run(service.reserve_run(admin, session, "admin"))
    assert db.active_runs == 6


def test_build_session_limit_default_and_admin_exemption(monkeypatch):
    monkeypatch.delenv("AMETRINE_BUILD_MAX_SESSIONS", raising=False)
    assert max_sessions() == 10
    user = SimpleNamespace(id=7, role_id=1)
    enforce_session_limit(user, 9)
    with pytest.raises(HTTPException) as exc:
        enforce_session_limit(user, 10)
    assert exc.value.status_code == 429
    admin = SimpleNamespace(id=8, role_id=3)
    enforce_session_limit(admin, 99)


def test_create_session_enforces_limit_in_transaction(monkeypatch):
    import uuid

    from src.build import service as service_module

    class _Db:
        def __init__(self, count: int) -> None:
            self.count = count
            self.added = []
            self.rolled_back = 0

        async def execute(self, stmt):
            return SimpleNamespace()

        async def scalar(self, stmt):
            return self.count

        def add(self, row):
            self.added.append(row)

        async def commit(self):
            return None

        async def refresh(self, row):
            if row.id is None:
                row.id = uuid.uuid4()

        async def rollback(self):
            self.rolled_back += 1

    async def fake_ensure_workspace(self, user):
        return SimpleNamespace(id=uuid.uuid4(), path="/tmp/does-not-matter")

    async def _noop_record(**kwargs):
        return None

    monkeypatch.setattr(BuildService, "ensure_workspace", fake_ensure_workspace)
    monkeypatch.setattr(service_module.bindings, "current", lambda role: "bound")
    monkeypatch.setattr(service_module.activity, "record", _noop_record)
    user = _user(role_id=1, user_id=7)

    monkeypatch.setenv("AMETRINE_BUILD_MAX_SESSIONS", "2")
    full = _Db(count=2)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(BuildService(full).create_session(user, title="x"))
    assert exc.value.status_code == 429
    assert full.added == []
    assert full.rolled_back == 1

    below = _Db(count=1)
    row = asyncio.run(BuildService(below).create_session(user, title="x"))
    assert row.title == "x"
    assert len(below.added) == 1
