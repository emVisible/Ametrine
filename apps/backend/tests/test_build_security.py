"""构建模式安全加固的回归测试。

这些用例刻意不依赖数据库与真实 dsh runtime：它们锁定「权限闸门、参数校验、
沙箱策略生成、审批详情解析」这些纯逻辑，真实进程边界由
`scripts/probe_build_sandbox.py` 与 `scripts/selfcheck_dsh.py` 覆盖。
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from src.build import lock, runtime_sandbox
from src.build.controller import SessionCreateIn, build_session_create
from src.build.dsh import EngineSupervisor, sanitized_env
from src.build.gateway import GatewayGrant
from src.build.preset_guard import guarded_preset_block
from src.build.service import BuildService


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
    monkeypatch.setenv("GH_TOKEN", "gh")
    monkeypatch.setenv("DSH_HOME", "/should-not-leak")
    grant = GatewayGrant(token="build-token", user_id=7, tenant_id=1, session_id="s1")
    env = EngineSupervisor()._runtime_env(grant, None, None)
    assert env["HOME"] == str(tmp_path / "home" / "u7")
    assert env["TMPDIR"] == str(tmp_path / "tmp" / "u7")
    assert env["AMETRINE_BUILD_TOKEN"] == "build-token"
    assert env["DSH_HOME"] == str(lock.home())
    assert "PATH" in env
    assert "GH_TOKEN" not in env


def test_log_redaction_masks_db_password_and_secret_key():
    from src.middleware.logger import redact_text

    text = redact_text(
        "postgresql+asyncpg://user:preview@localhost:5432/ametrine "
        "SECRET_KEY=abcdef123 redis://:redispw@127.0.0.1:6379/0"
    )
    assert "preview" not in text
    assert "abcdef123" not in text
    assert "redispw" not in text
    assert text.count("****") >= 3


def test_env_and_log_are_owner_only():
    import stat
    from pathlib import Path

    from src.config import ENV_FILE, LOG_FILE
    from src.middleware.logger import _secure_file

    _secure_file(ENV_FILE)
    _secure_file(LOG_FILE)
    for path in (ENV_FILE, LOG_FILE):
        assert stat.S_IMODE(Path(path).stat().st_mode) == 0o600


def test_resume_pins_workspace_write_permission():
    from src.build.dsh import DshRuntime

    calls: list[tuple[str, dict | None]] = []

    class _Runtime(DshRuntime):
        def __init__(self) -> None:  # noqa: D401 - 只测参数透传
            pass

        async def request(self, method, params=None, *, timeout=60.0):
            calls.append((method, params))
            return {}

    asyncio.run(_Runtime().resume("s1"))
    assert calls == [("session/resume", {"sessionId": "s1", "permissionMode": "workspace-write"})]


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
