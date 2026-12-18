"""S1-T2: 按项目/会话能力生成外层沙箱策略 + 真实探针。"""

from __future__ import annotations

import asyncio
import shutil
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.build import capabilities, dsh as dsh_module, lock, runtime_sandbox
from src.build.dsh import EngineSupervisor
from src.build.gateway import GatewayGrant


def test_capabilities_accept_full_network_and_reject_unknown_mode():
    caps = capabilities.normalize_capabilities({"network": {"mode": "full"}})
    assert caps["network"] == {"mode": "full", "hosts": []}

    effective = capabilities.effective_capabilities(
        {"network": {"mode": "allowlist", "hosts": ["registry.npmjs.org"]}},
        {"network": {"mode": "full"}},
    )
    assert effective["network"] == {"mode": "full", "hosts": ["registry.npmjs.org"]}

    with pytest.raises(ValueError, match="network.mode"):
        capabilities.normalize_capabilities({"network": {"mode": "raw"}})
    with pytest.raises(ValueError, match="network.hosts"):
        capabilities.normalize_capabilities(
            {"network": {"mode": "full", "hosts": ["https://example.com/x"]}}
        )


def _policy(tmp_path: Path, **kwargs) -> runtime_sandbox.SandboxPolicy:
    workspace = tmp_path / "project"
    dsh_home = tmp_path / "dsh-home"
    build_home = tmp_path / "build-home"
    tmp_dir = build_home / "tmp"
    extra = tmp_path / "extra-root"
    assets = tmp_path / "asset-root"
    for path in (workspace, dsh_home, build_home, tmp_dir, extra, assets):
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
        user_home=(tmp_path / "host-home").resolve(),
        global_profiles=(lock.home() / "profiles").resolve(),
        node_prefix=None,
        extra_read_roots=[extra] if kwargs.get("extra", True) else (),
        asset_roots=[assets] if kwargs.get("assets", True) else (),
        write_enabled=kwargs.get("write_enabled", True),
        proxy_port=kwargs.get("proxy_port"),
    )


def test_seatbelt_profile_allows_capability_roots_but_denies_env_and_sensitive(tmp_path):
    policy = _policy(tmp_path, proxy_port=41234)
    profile = runtime_sandbox.seatbelt_profile(policy)
    read_line = next(line for line in profile.splitlines() if line.startswith("(allow file-read* "))
    extra = (tmp_path / "extra-root").resolve()
    assets = (tmp_path / "asset-root").resolve()
    assert f'(subpath "{extra}")' in read_line
    assert f'(subpath "{assets}")' in read_line
    assert f'(subpath "{policy.workspace}")' in read_line
    # .env 在 read allow 之后显式拒绝（顺序即优先级）
    assert '(deny file-read* (regex #"^.*/\\.env(\\.[^/]+)?$"))' in profile
    read_allow_index = profile.index("(allow file-read* ")
    env_deny_index = profile.index('(deny file-read* (regex #"^.*/\\.env')
    assert env_deny_index > read_allow_index
    assert '(deny file-read* (subpath "' in profile
    # 只有网关端口与代理端口被放行
    assert '(allow network-outbound (remote ip "localhost:3000"))' in profile
    assert '(allow network-outbound (remote ip "localhost:41234"))' in profile


def test_seatbelt_profile_readonly_project_and_extra_roots_not_writable(tmp_path):
    policy = _policy(tmp_path, write_enabled=False)
    profile = runtime_sandbox.seatbelt_profile(policy)
    write_line = next(line for line in profile.splitlines() if line.startswith("(allow file-write*"))
    assert f'(subpath "{policy.workspace}")' not in write_line
    assert f'(subpath "{policy.dsh_home}")' in write_line
    assert f'(subpath "{policy.build_home}")' in write_line
    read_line = next(line for line in profile.splitlines() if line.startswith("(allow file-read* "))
    assert f'(subpath "{policy.workspace}")' in read_line

    writable = _policy(tmp_path, write_enabled=True)
    write_line2 = next(
        line for line in runtime_sandbox.seatbelt_profile(writable).splitlines()
        if line.startswith("(allow file-write*")
    )
    assert f'(subpath "{writable.workspace}")' in write_line2
    assert '(subpath "' + str((tmp_path / "extra-root").resolve()) + '")' not in write_line2
    assert '(subpath "' + str((tmp_path / "asset-root").resolve()) + '")' not in write_line2


def test_real_probe_enforces_project_extra_asset_and_env_boundaries():
    if runtime_sandbox.platform_kind() != "seatbelt":
        pytest.skip("需要 macOS Seatbelt 外层沙箱（Linux/WSL2 已明确不支持）")
    token = uuid.uuid4().hex[:8]
    base = lock.build_home_root() / f".pytest-probe-{token}"
    workspace = lock.projects_root() / f".pytest-project-{token}"
    extra = lock.projects_root() / f".pytest-extra-{token}"
    assets = lock.projects_root() / f".pytest-assets-{token}"
    other = lock.projects_root() / f".pytest-other-{token}"
    dsh_home = base / "dsh"
    build_home = base / "home"
    tmp_dir = build_home / "tmp"
    try:
        for path in (workspace, extra, assets, other, dsh_home, build_home, tmp_dir):
            path.mkdir(parents=True, exist_ok=True)
        markers = {
            "workspace": workspace / "marker.txt",
            "extra": extra / "marker.txt",
            "asset": assets / "marker.txt",
        }
        for path in markers.values():
            path.write_text("probe", encoding="utf-8")
        secret_env = workspace / ".env"
        secret_env.write_text("SECRET=1\n", encoding="utf-8")
        other_secret = other / "secret.txt"
        other_secret.write_text("other", encoding="utf-8")

        with runtime_sandbox._probe_gateway() as (gateway_url, chat_url):
            policy = runtime_sandbox.SandboxPolicy(
                user_id=0,
                workspace=workspace,
                dsh_home=dsh_home,
                build_home=build_home,
                tmp_dir=tmp_dir,
                runtime_dir=lock.runtime_dir().resolve(),
                bundle_dir=lock.bundle_dir().resolve(),
                repo_root=lock.ROOT.resolve(),
                gateway_url=gateway_url,
                user_home=Path.home().resolve(),
                global_profiles=(lock.home() / "profiles").resolve(),
                node_prefix=runtime_sandbox._node_prefix(),
                extra_read_roots=(extra,),
                asset_roots=(assets,),
                write_enabled=True,
            )
            result = runtime_sandbox.run_probe(
                policy,
                allowed_reads=list(markers.values()),
                allowed_writes=[workspace / "write-ok", dsh_home / "write-ok", build_home / "write-ok"],
                denied_reads=[secret_env, other_secret, Path.home().resolve() / ".ssh"],
                denied_writes=[
                    extra / "write-no",
                    assets / "write-no",
                    other / "write-no",
                ],
                gateway_mode="http",
                gateway_token="probe",
                gateway_url=gateway_url + "/models",
                gateway_chat_url=chat_url,
            )
            readonly_policy = runtime_sandbox.SandboxPolicy(
                user_id=0,
                workspace=workspace,
                dsh_home=dsh_home,
                build_home=build_home,
                tmp_dir=tmp_dir,
                runtime_dir=lock.runtime_dir().resolve(),
                bundle_dir=lock.bundle_dir().resolve(),
                repo_root=lock.ROOT.resolve(),
                gateway_url=gateway_url,
                user_home=Path.home().resolve(),
                global_profiles=(lock.home() / "profiles").resolve(),
                node_prefix=runtime_sandbox._node_prefix(),
                extra_read_roots=(extra,),
                asset_roots=(assets,),
                write_enabled=False,
            )
            readonly_result = runtime_sandbox.run_probe(
                readonly_policy,
                allowed_reads=[markers["workspace"], markers["asset"]],
                denied_writes=[workspace / "write-no"],
                gateway_mode="tcp",
            )
        assert result["ok"] is True, result
        checks = result["checks"]
        for path in markers.values():
            assert checks[f"read:{path}"]["ok"] is True
        assert checks[f"deny-read:{secret_env}"]["ok"] is True
        assert checks[f"deny-read:{other_secret}"]["ok"] is True
        assert checks[f"deny-write:{extra / 'write-no'}"]["ok"] is True
        assert checks[f"deny-write:{assets / 'write-no'}"]["ok"] is True
        assert readonly_result["ok"] is True, readonly_result
        assert readonly_result["checks"][f"deny-write:{workspace / 'write-no'}"]["ok"] is True
    finally:
        for path in (base, workspace, extra, assets, other):
            shutil.rmtree(path, ignore_errors=True)


def test_restart_workspace_sessions_kills_runtime(monkeypatch):
    killed: list[str] = []

    class _Runtime:
        async def kill(self):
            killed.append("killed")

    class _Service:
        def __init__(self, db):
            pass

        async def cancel_interactions(self, *args, **kwargs):
            return None

        async def finish_run(self, *args, **kwargs):
            return None

        async def append_event(self, *args, **kwargs):
            return None

    class _Ctx:
        async def __aenter__(self):
            return object()

        async def __aexit__(self, *args):
            return False

    monkeypatch.setattr(dsh_module, "async_session", lambda: _Ctx())
    monkeypatch.setattr(dsh_module, "BuildService", _Service)
    supervisor = EngineSupervisor()
    entry = SimpleNamespace(
        session_id="11111111-1111-1111-1111-111111111111",
        workspace_id="ws-1",
        runtime=_Runtime(),
        run_id=None,
        monitor_task=None,
        idle_task=None,
        closing=False,
    )
    supervisor._entries[entry.session_id] = entry
    stopped = asyncio.run(supervisor.restart_workspace_sessions("ws-1"))
    assert stopped == 1
    assert killed == ["killed"]
    assert supervisor._entries == {}


def test_start_turn_policy_uses_effective_capabilities(monkeypatch, tmp_path):
    """start_turn 必须把项目默认 + 会话覆盖的能力交给沙箱策略构造。"""
    from src.build import service as service_module

    sid = "55555555-5555-5555-5555-555555555555"
    workspace = tmp_path / "project"
    workspace.mkdir()
    extra = tmp_path / "extra"
    extra.mkdir()
    monkeypatch.setattr(lock, "runtimes_root", lambda: tmp_path / "runtimes")
    monkeypatch.setattr(lock, "migrate_legacy_sessions", lambda uid: 0)
    monkeypatch.setattr(lock, "user_build_home", lambda uid: tmp_path / "home" / f"u{uid}")
    monkeypatch.setattr(lock, "user_tmp", lambda uid: tmp_path / "home" / f"u{uid}" / "tmp")
    monkeypatch.setattr(lock, "user_dsh_home", lambda uid: tmp_path / "dsh" / f"u{uid}")
    monkeypatch.setattr(lock, "project_roots", lambda: [tmp_path.resolve()])
    monkeypatch.setattr(lock, "asset_roots", lambda: [])

    class _Db:
        async def get(self, model, key):
            if model is dsh_module.BuildWorkspace:
                return SimpleNamespace(
                    path=str(workspace),
                    root_path=str(workspace),
                    capabilities={
                        "network": {"mode": "off", "hosts": []},
                        "extra_read_roots": [],
                        "git": {"enabled": False, "provider": "github", "scopes": []},
                        "write": True,
                    },
                )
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
                id=sid,
                workspace_id="ws-1",
                kind="build",
                meta={
                    "capabilities": {
                        "extra_read_roots": [str(extra)],
                        "write": False,
                    }
                },
            )

        async def begin_run(self, user, session, prompt, attachments=None):
            return SimpleNamespace(id=uuid.uuid4())

        async def finish_run(self, *args, **kwargs):
            return None

        async def cancel_interactions(self, *args, **kwargs):
            return None

        async def append_event(self, *args, **kwargs):
            return None

    captured: dict = {}

    def fake_for_user(user_id, workspace_arg, dsh_home, **kwargs):
        captured.update(kwargs)
        captured["workspace"] = Path(workspace_arg)
        raise RuntimeError("stop-after-policy")

    class _Runtime:
        def __init__(self, **kwargs):
            self.proc = None
            self.grant = kwargs["grant"]

        async def start(self):
            raise RuntimeError("should-not-start")

        async def kill(self):
            return None

    monkeypatch.setattr(dsh_module, "async_session", lambda: _Ctx())
    monkeypatch.setattr(dsh_module, "BuildService", _Service)
    monkeypatch.setattr(dsh_module, "DshRuntime", _Runtime)
    monkeypatch.setattr(service_module.activity, "record", lambda **kw: asyncio.sleep(0))
    monkeypatch.setattr(
        runtime_sandbox.SandboxPolicy, "for_user", staticmethod(fake_for_user)
    )
    supervisor = EngineSupervisor()
    monkeypatch.setattr(supervisor, "ensure_profiles", lambda: asyncio.sleep(0))
    monkeypatch.setattr(dsh_module, "issue_grant", lambda **kw: GatewayGrant(**{"token": "t", "user_id": kw["user_id"], "tenant_id": kw["tenant_id"], "session_id": kw["session_id"]}))
    monkeypatch.setattr(supervisor, "_session_overlay", lambda *a, **k: tmp_path / "overlay.yml")

    async def run():
        with pytest.raises(RuntimeError, match="stop-after-policy"):
            await supervisor.start_turn(
                SimpleNamespace(id=7, tenant_id=1), sid, "hi"
            )

    asyncio.run(run())
    assert captured["workspace"] == workspace.resolve()
    assert captured["write_enabled"] is False
    assert [Path(p) for p in captured["extra_read_roots"]] == [extra.resolve()]


def test_start_turn_full_network_starts_proxy_with_proxy_port(monkeypatch, tmp_path):
    """full 模式即使 hosts 为空也要起代理，并把代理端口交给沙箱策略与环境。"""
    from src.build import service as service_module

    sid = "66666666-6666-6666-6666-666666666666"
    workspace = tmp_path / "project"
    workspace.mkdir()
    monkeypatch.setattr(lock, "runtimes_root", lambda: tmp_path / "runtimes")
    monkeypatch.setattr(lock, "migrate_legacy_sessions", lambda uid: 0)
    monkeypatch.setattr(lock, "user_build_home", lambda uid: tmp_path / "home" / f"u{uid}")
    monkeypatch.setattr(lock, "user_tmp", lambda uid: tmp_path / "home" / f"u{uid}" / "tmp")
    monkeypatch.setattr(lock, "user_dsh_home", lambda uid: tmp_path / "dsh" / f"u{uid}")
    monkeypatch.setattr(lock, "project_roots", lambda: [tmp_path.resolve()])
    monkeypatch.setattr(lock, "asset_roots", lambda: [])

    class _Db:
        async def get(self, model, key):
            if model is dsh_module.BuildWorkspace:
                return SimpleNamespace(
                    path=str(workspace),
                    root_path=str(workspace),
                    capabilities={"network": {"mode": "full", "hosts": []}},
                )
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
                id=sid,
                workspace_id="ws-1",
                kind="build",
                meta={},
            )

        async def begin_run(self, user, session, prompt, attachments=None):
            return SimpleNamespace(id=uuid.uuid4())

        async def finish_run(self, *args, **kwargs):
            return None

        async def cancel_interactions(self, *args, **kwargs):
            return None

        async def append_event(self, *args, **kwargs):
            return None

    started_proxies: list[dict] = []

    class _FakeProxy:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.port = 43219
            self.url = f"http://127.0.0.1:{self.port}"
            self.stopped = False

        async def start(self):
            started_proxies.append({"args": self.kwargs, "port": self.port})

        async def stop(self):
            self.stopped = True

    captured: dict = {}

    def fake_for_user(user_id, workspace_arg, dsh_home, **kwargs):
        captured.update(kwargs)
        return SimpleNamespace(**kwargs)

    class _Runtime:
        def __init__(self, **kwargs):
            self.proc = None
            self.grant = kwargs["grant"]
            captured["env"] = kwargs["env"]

        async def start(self):
            raise RuntimeError("stop-after-start")

        async def kill(self):
            return None

    monkeypatch.setattr(dsh_module, "async_session", lambda: _Ctx())
    monkeypatch.setattr(dsh_module, "BuildService", _Service)
    monkeypatch.setattr(dsh_module, "DshRuntime", _Runtime)
    monkeypatch.setattr(dsh_module.proxy_module, "BuildProxy", _FakeProxy)
    monkeypatch.setattr(service_module.activity, "record", lambda **kw: asyncio.sleep(0))
    monkeypatch.setattr(
        runtime_sandbox.SandboxPolicy, "for_user", staticmethod(fake_for_user)
    )
    supervisor = EngineSupervisor()
    monkeypatch.setattr(supervisor, "ensure_profiles", lambda: asyncio.sleep(0))
    monkeypatch.setattr(
        dsh_module,
        "issue_grant",
        lambda **kw: GatewayGrant(
            token="t",
            user_id=kw["user_id"],
            tenant_id=kw["tenant_id"],
            session_id=kw["session_id"],
        ),
    )
    monkeypatch.setattr(supervisor, "_session_overlay", lambda *a, **k: tmp_path / "overlay.yml")

    async def run():
        with pytest.raises(RuntimeError, match="stop-after-start"):
            await supervisor.start_turn(SimpleNamespace(id=7, tenant_id=1), sid, "hi")

    asyncio.run(run())
    assert len(started_proxies) == 1
    assert started_proxies[0]["args"]["mode"] == "full"
    assert started_proxies[0]["args"]["allowlist"] == []
    assert captured["proxy_port"] == 43219
    assert captured["env"]["HTTP_PROXY"] == "http://127.0.0.1:43219"
    assert captured["env"]["HTTPS_PROXY"] == "http://127.0.0.1:43219"
