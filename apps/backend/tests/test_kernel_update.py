"""dsh 内核层（src.kernel）的版本解析、安装/更新、回滚与自动更新策略测试。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from fastapi import HTTPException

from src.kernel import controller as kernel_controller
from src.kernel import service as kernel_service
from src.kernel.service import KernelError, KernelService


def _write_runtime(root: Path, version: str, *, validated: bool = False) -> Path:
    runtime = root / "runtimes" / version
    pkg_dir = runtime / "node_modules" / "@deepseek-ai" / "dsh"
    pkg_dir.mkdir(parents=True, exist_ok=True)
    (pkg_dir / "package.json").write_text(json.dumps({"version": version}), encoding="utf-8")
    bin_dir = runtime / "node_modules" / ".bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    binary = bin_dir / "dsh"
    binary.write_text("#!/bin/sh\necho " + version + "\n", encoding="utf-8")
    binary.chmod(0o755)
    if validated:
        (runtime / ".ametrine-validated").write_text(version + "\n", encoding="utf-8")
    return runtime


def _lock_version() -> str:
    return str(kernel_service.lock_config()["version"])


@pytest.fixture
def kernel_root(monkeypatch, tmp_path):
    root = tmp_path / "dsh"
    monkeypatch.setenv("AMETRINE_DSH_ROOT", str(root))
    _write_runtime(root, _lock_version())
    return root


def test_compare_versions_handles_prerelease_and_numeric_ids():
    assert kernel_service.compare_versions("0.4.0-rc.1", "0.3.0-rc.2") > 0
    assert kernel_service.compare_versions("0.3.0-rc.10", "0.3.0-rc.2") > 0
    assert kernel_service.compare_versions("0.3.0", "0.3.0-rc.9") > 0
    assert kernel_service.compare_versions("0.3.0-rc.2", "0.3.0-rc.2") == 0
    assert kernel_service.compare_versions("0.2.3", "0.3.0-alpha.1") < 0


def test_registry_client_kwargs_ignores_socks_proxy(monkeypatch):
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("ALL_PROXY", "socks5://127.0.0.1:7890")
    monkeypatch.setenv("all_proxy", "socks5://127.0.0.1:7890")
    kwargs = kernel_service.registry_client_kwargs()
    assert kwargs["trust_env"] is False
    assert "proxy" not in kwargs
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:8080")
    monkeypatch.setenv("https_proxy", "http://127.0.0.1:8080")
    kwargs = kernel_service.registry_client_kwargs()
    assert kwargs["proxy"] == "http://127.0.0.1:8080"


def test_active_version_falls_back_to_lock_and_respects_pointer(kernel_root):
    locked = _lock_version()
    assert kernel_service.active_version() == locked
    _write_runtime(kernel_root, "0.4.0-rc.1")
    state = kernel_service.read_state()
    state["active_version"] = "0.4.0-rc.1"
    kernel_service.write_state(state)
    assert kernel_service.active_version() == "0.4.0-rc.1"
    # 指向未安装版本时回落锁文件版本，而不是把运行时打挂。
    state["active_version"] = "9.9.9"
    kernel_service.write_state(state)
    assert kernel_service.active_version() == locked


def test_build_lock_resolves_pointer_through_kernel_layer(kernel_root, monkeypatch):
    from src.build import lock

    monkeypatch.setenv("AMETRINE_DSH_ROOT", str(kernel_root))
    locked = _lock_version()
    assert lock.version() == locked
    assert lock.runtime_dir() == kernel_service.runtime_dir(locked)

    _write_runtime(kernel_root, "0.4.0-rc.1")
    state = kernel_service.read_state()
    state["active_version"] = "0.4.0-rc.1"
    kernel_service.write_state(state)
    assert lock.version() == "0.4.0-rc.1"
    assert lock.runtime_dir() == kernel_root / "runtimes" / "0.4.0-rc.1"


def test_check_latest_caches_registry_metadata_and_records_errors(kernel_root, monkeypatch):
    service = KernelService()

    async def fake_registry():
        return {
            "dist-tags": {"latest": "0.4.0-rc.1"},
            "versions": {"0.3.0-rc.2": {}, "0.4.0-rc.1": {}, "0.4.0-alpha.3": {}},
        }

    monkeypatch.setattr(service, "_fetch_registry", fake_registry)
    state = asyncio.run(service.check_latest(force=True))
    assert state["latest_version"] == "0.4.0-rc.1"
    assert state["versions"][0] == "0.4.0-rc.1"
    assert state["last_check_error"] is None
    status = asyncio.run(service.status())
    assert status["update_available"] is True
    assert status["latest_version"] == "0.4.0-rc.1"

    async def failing_registry():
        raise RuntimeError("registry unreachable")

    monkeypatch.setattr(service, "_fetch_registry", failing_registry)
    with pytest.raises(KernelError) as exc:
        asyncio.run(service.check_latest(force=True))
    assert "检查更新失败" in str(exc.value)
    state = kernel_service.read_state()
    assert "registry unreachable" in state["last_check_error"]
    assert state["latest_version"] == "0.4.0-rc.1"


def test_update_installs_validates_switches_and_notifies(kernel_root, monkeypatch):
    service = KernelService()
    switched: list[str] = []

    async def listener(version: str) -> None:
        switched.append(version)

    service.add_switch_listener(listener)

    async def fake_npm_install(version: str, target: Path) -> None:
        pkg = target / "node_modules" / "@deepseek-ai" / "dsh" / "package.json"
        pkg.parent.mkdir(parents=True, exist_ok=True)
        pkg.write_text(json.dumps({"version": version}), encoding="utf-8")
        binary = target / "node_modules" / ".bin" / "dsh"
        binary.parent.mkdir(parents=True, exist_ok=True)
        binary.write_text("#!/bin/sh\necho " + version + "\n", encoding="utf-8")
        binary.chmod(0o755)

    async def fake_validate(path: Path, version: str) -> None:
        assert json.loads((path / "node_modules" / "@deepseek-ai" / "dsh" / "package.json").read_text())["version"] == version

    monkeypatch.setattr(service, "_npm_install", fake_npm_install)
    monkeypatch.setattr(service, "validate_runtime", fake_validate)

    status = asyncio.run(service.update("0.4.0-rc.1"))
    assert status["active_version"] == "0.4.0-rc.1"
    assert status["previous_version"] == _lock_version()
    assert status["last_update"]["status"] == "ok"
    assert status["last_update"]["version"] == "0.4.0-rc.1"
    assert switched == ["0.4.0-rc.1"]
    assert (kernel_root / "runtimes" / "0.4.0-rc.1" / ".ametrine-validated").read_text().strip() == "0.4.0-rc.1"
    assert kernel_service.active_version() == "0.4.0-rc.1"


def test_update_failure_keeps_pointer_and_cleans_temp_dir(kernel_root, monkeypatch):
    service = KernelService()

    async def fake_npm_install(version: str, target: Path) -> None:
        pkg = target / "node_modules" / "@deepseek-ai" / "dsh" / "package.json"
        pkg.parent.mkdir(parents=True, exist_ok=True)
        pkg.write_text(json.dumps({"version": version}), encoding="utf-8")

    async def failing_validate(path: Path, version: str) -> None:
        raise KernelError("升级自检未通过：boom")

    monkeypatch.setattr(service, "_npm_install", fake_npm_install)
    monkeypatch.setattr(service, "validate_runtime", failing_validate)
    with pytest.raises(KernelError) as exc:
        asyncio.run(service.update("0.4.0-rc.1"))
    assert "boom" in str(exc.value)
    assert kernel_service.active_version() == _lock_version()
    assert not (kernel_root / "runtimes" / "0.4.0-rc.1").exists()
    assert list((kernel_root / "runtimes").glob(".install-*")) == []
    state = kernel_service.read_state()
    assert state["last_update"]["status"] == "failed"
    assert "boom" in state["last_update"]["error"]


def test_start_update_runs_in_background_and_rejects_concurrent(kernel_root, monkeypatch):
    service = KernelService()
    gate = asyncio.Event()

    async def fake_install(version: str, target: Path) -> None:
        pkg = target / "node_modules" / "@deepseek-ai" / "dsh" / "package.json"
        pkg.parent.mkdir(parents=True, exist_ok=True)
        pkg.write_text(json.dumps({"version": version}), encoding="utf-8")
        binary = target / "node_modules" / ".bin" / "dsh"
        binary.parent.mkdir(parents=True, exist_ok=True)
        binary.write_text("#!/bin/sh\necho " + version + "\n", encoding="utf-8")
        binary.chmod(0o755)

    async def fake_validate(path: Path, version: str) -> None:
        await gate.wait()

    monkeypatch.setattr(service, "_npm_install", fake_install)
    monkeypatch.setattr(service, "validate_runtime", fake_validate)

    async def run() -> None:
        started = await service.start_update("0.4.0-rc.1")
        assert started["operation"]["kind"] == "update"
        with pytest.raises(KernelError):
            await service.start_update("0.4.0-rc.1")
        gate.set()
        assert service._update_task is not None
        await service._update_task
        final = await service.status()
        assert final["operation"] is None
        assert final["active_version"] == "0.4.0-rc.1"

    asyncio.run(run())


def test_rollback_restores_previous_installed_version(kernel_root, monkeypatch):
    service = KernelService()
    _write_runtime(kernel_root, "0.4.0-rc.1", validated=True)
    state = kernel_service.read_state()
    state["active_version"] = "0.4.0-rc.1"
    state["previous_version"] = _lock_version()
    kernel_service.write_state(state)
    switched: list[str] = []
    service.add_switch_listener(lambda version: switched.append(version))

    result = asyncio.run(service.rollback())
    assert result["active_version"] == _lock_version()
    assert result["previous_version"] == "0.4.0-rc.1"
    assert result["last_update"]["kind"] == "rollback"
    assert switched == [_lock_version()]

    # 无上一版本时给出明确错误而不是静默不动。
    state = kernel_service.read_state()
    state["previous_version"] = None
    kernel_service.write_state(state)
    with pytest.raises(KernelError):
        asyncio.run(service.rollback())


def test_set_auto_update_persists_and_triggers_immediate_check(kernel_root, monkeypatch):
    service = KernelService()
    triggered: list[bool] = []

    async def fake_auto_once() -> None:
        triggered.append(True)

    monkeypatch.setattr(service, "_auto_update_once", fake_auto_once)

    async def run() -> None:
        status = await service.set_auto_update(True)
        assert status["auto_update"] is True
        await asyncio.sleep(0)
        assert triggered == [True]
        status = await service.set_auto_update(False)
        assert status["auto_update"] is False

    asyncio.run(run())
    assert kernel_service.read_state()["auto_update"] is False


def test_auto_update_once_skips_failed_version_within_backoff(kernel_root, monkeypatch):
    service = KernelService()

    async def fake_check_latest(*, force: bool = False):
        state = kernel_service.read_state()
        state["latest_version"] = "0.4.0-rc.1"
        state["last_checked_at"] = kernel_service.iso_now()
        kernel_service.write_state(state)
        return state

    async def failing_update(version=None, *, preclaimed=False):
        raise KernelError("selfcheck failed")

    monkeypatch.setattr(service, "check_latest", fake_check_latest)
    monkeypatch.setattr(service, "update", failing_update)
    state = kernel_service.read_state()
    state["auto_update"] = True
    kernel_service.write_state(state)

    asyncio.run(service._auto_update_once())
    state = kernel_service.read_state()
    assert state["last_auto_attempt"]["version"] == "0.4.0-rc.1"
    assert "selfcheck failed" in state["last_auto_attempt"]["error"]

    calls: list[str] = []

    async def counting_update(version=None, *, preclaimed=False):
        calls.append(str(version))

    monkeypatch.setattr(service, "update", counting_update)
    asyncio.run(service._auto_update_once())
    # 24h 退避期内不重复自动尝试同一失败版本。
    assert calls == []


def test_kernel_routes_registered_and_controller_validation():
    from main import app

    paths = app.openapi()["paths"]
    assert "get" in paths["/api/kernel/dsh"]
    assert "post" in paths["/api/kernel/dsh/check"]
    assert "post" in paths["/api/kernel/dsh/update"]
    assert "post" in paths["/api/kernel/dsh/rollback"]
    assert "put" in paths["/api/kernel/dsh/settings"]

    class FakeKernel:
        def __init__(self) -> None:
            self.updated: list[str | None] = []

        async def start_update(self, version=None):
            self.updated.append(version)
            return {"operation": {"kind": "update", "version": version}}

    fake = FakeKernel()
    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            kernel_controller.kernel_update(
                kernel_controller.UpdateIn(version="0.4.0-rc.1", confirm=False),
                _user=object(),
                kernel=fake,
            )
        )
    assert exc.value.status_code == 422
    result = asyncio.run(
        kernel_controller.kernel_update(
            kernel_controller.UpdateIn(version="0.4.0-rc.1", confirm=True),
            _user=object(),
            kernel=fake,
        )
    )
    assert result["operation"]["version"] == "0.4.0-rc.1"
    assert fake.updated == ["0.4.0-rc.1"]
