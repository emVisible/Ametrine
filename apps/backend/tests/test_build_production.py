"""M4 S4-T1: 生产静态托管、单 worker 锁、launchd 服务、日志轮转与 /health 探针。"""

from __future__ import annotations

import asyncio
import importlib.util
import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.production import (
    SingleWorkerError,
    acquire_single_worker_lock,
    resolve_frontend_file,
    serve_frontend,
)

ROOT = Path(__file__).resolve().parents[3]


def _load_script(name: str):
    path = ROOT / "scripts" / name
    spec = importlib.util.spec_from_file_location(f"script_{name.replace('.', '_')}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_production_static_hosting_and_spa_fallback(tmp_path, monkeypatch):
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><div id=\"root\"></div>", encoding="utf-8")
    (dist / "assets" / "app.js").write_text("console.log('ok')", encoding="utf-8")
    (dist / "manifest.webmanifest").write_text('{"name":"Ametrine"}', encoding="utf-8")
    (dist / "mobile-sw.js").write_text("self.addEventListener('push', () => {})", encoding="utf-8")
    secret = tmp_path / "secret.txt"
    secret.write_text("TOP-SECRET", encoding="utf-8")
    (dist / "leak.txt").symlink_to(secret)

    monkeypatch.setenv("AMETRINE_ENV", "production")
    monkeypatch.setenv("AMETRINE_FRONTEND_DIST", str(dist))

    app = FastAPI()

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.get("/api/ping")
    def ping():
        return {"pong": True}

    @app.get("/{full_path:path}", include_in_schema=False)
    def frontend(full_path: str):
        return serve_frontend(full_path)

    client = TestClient(app)
    root = client.get("/")
    assert root.status_code == 200
    assert 'id="root"' in root.text
    assert "no-store" in root.headers["cache-control"]

    asset = client.get("/assets/app.js")
    assert asset.status_code == 200
    assert "console.log" in asset.text
    assert "immutable" in asset.headers["cache-control"]

    manifest = client.get("/manifest.webmanifest")
    assert manifest.status_code == 200
    assert manifest.headers["content-type"].startswith("application/manifest+json")
    sw = client.get("/mobile-sw.js")
    assert sw.status_code == 200
    assert "no-cache" in sw.headers["cache-control"]
    assert sw.headers.get("service-worker-allowed") == "/"

    # 深链接回退 index.html；缺失的 assets 不能回 HTML
    deep = client.get("/build/workbench")
    assert deep.status_code == 200 and 'id="root"' in deep.text
    assert client.get("/assets/missing.js").status_code == 404
    # 未知 API 不被 SPA 吞掉
    assert client.get("/api/not-found").status_code == 404
    # 显式路由优先
    assert client.get("/health").json() == {"status": "ok"}
    assert client.get("/api/ping").json() == {"pong": True}
    # 逃逸符号链接不泄漏外部文件（回退为 index.html）
    leak = client.get("/leak.txt")
    assert "TOP-SECRET" not in leak.text
    assert resolve_frontend_file(dist, "../secret.txt") is None
    assert resolve_frontend_file(dist, "/etc/passwd") is None


def test_development_root_redirects_to_docs(tmp_path, monkeypatch):
    monkeypatch.delenv("AMETRINE_ENV", raising=False)
    monkeypatch.delenv("AMETRINE_SERVE_FRONTEND", raising=False)
    app = FastAPI()

    @app.get("/{full_path:path}", include_in_schema=False)
    def frontend(full_path: str):
        return serve_frontend(full_path)

    client = TestClient(app)
    resp = client.get("/", follow_redirects=False)
    assert resp.status_code in (302, 307)
    assert resp.headers["location"] == "/docs"
    assert client.get("/build").status_code == 404


def test_single_worker_lock_is_exclusive_and_reports_holder(tmp_path):
    lock_path = tmp_path / "backend.lock"
    holder = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import sys; from src.production import acquire_single_worker_lock; "
            "lock=acquire_single_worker_lock(sys.argv[1]); print('locked', flush=True); "
            "sys.stdin.readline(); lock.release()",
            str(lock_path),
        ],
        cwd=str(ROOT / "apps" / "backend"),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={**os.environ, "PYTHONPATH": str(ROOT / "apps" / "backend")},
    )
    try:
        assert holder.stdout is not None
        assert holder.stdout.readline().strip() == "locked"
        with pytest.raises(SingleWorkerError) as exc:
            acquire_single_worker_lock(lock_path)
        assert "单 worker" in str(exc.value)
        assert str(holder.pid) in str(exc.value)
    finally:
        if holder.stdin is not None:
            holder.stdin.close()
        holder.wait(timeout=5)
    lock = acquire_single_worker_lock(lock_path)
    lock.release()
    lock2 = acquire_single_worker_lock(lock_path)
    lock2.release()


def test_production_runner_log_rotation_and_command(tmp_path):
    runner = _load_script("production_runner.py")
    cmd = runner.build_uvicorn_command("127.0.0.1", 3100, 15)
    assert "main:app" in cmd and "--reload" not in cmd
    assert not any(arg == "--workers" or arg.startswith("--workers=") for arg in cmd)
    assert cmd[cmd.index("--port") + 1] == "3100"
    env = runner.production_env("127.0.0.1", 3100)
    assert env["AMETRINE_ENV"] == "production"
    assert env["AMETRINE_SERVE_FRONTEND"] == "1"
    assert "3100" in env["AMETRINE_BUILD_GATEWAY_BASE"]

    log = tmp_path / "logs" / "backend.log"
    writer = runner.RotatingLogWriter(log, max_bytes=16, backups=2)
    writer.open()
    for i in range(8):
        writer.write(f"line-{i}-abcdef\n")
    writer.close()
    assert log.is_file()
    assert log.with_name("backend.log.1").is_file()
    assert not log.with_name("backend.log.3").exists()
    # 最近一行留在当前日志，不被轮转丢掉
    assert "line-7-abcdef" in log.read_text()
    assert oct(log.stat().st_mode & 0o777) == "0o600"


def test_launchd_script_install_restart_uninstall(tmp_path):
    agents = tmp_path / "agents"
    logs = tmp_path / "logs"
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<div id=\"root\"></div>", encoding="utf-8")
    fake_ctl = tmp_path / "fake-launchctl"
    fake_log = tmp_path / "launchctl.log"
    fake_ctl.write_text(
        "#!/bin/bash\nprintf '%s\\n' \"$*\" >> \"$FAKE_LAUNCHCTL_LOG\"\nexit 0\n",
        encoding="utf-8",
    )
    fake_ctl.chmod(0o755)
    env = {
        **os.environ,
        "AMETRINE_LAUNCHD_LABEL": "com.example.ametrine.test",
        "AMETRINE_LAUNCHD_DIR": str(agents),
        "AMETRINE_LAUNCHD_LOG_DIR": str(logs),
        "AMETRINE_FRONTEND_DIST": str(dist),
        "AMETRINE_BACKEND_PYTHON": sys.executable,
        "AMETRINE_UVICORN_BIN": sys.executable,
        "AMETRINE_BACKEND_PORT": "3999",
        "AMETRINE_LAUNCHCTL": str(fake_ctl),
        "FAKE_LAUNCHCTL_LOG": str(fake_log),
    }
    script = str(ROOT / "scripts" / "launchd_ametrine.sh")
    install = subprocess.run(["bash", script, "install"], env=env, capture_output=True, text=True)
    assert install.returncode == 0, install.stderr
    plist_path = agents / "com.example.ametrine.test.plist"
    assert plist_path.is_file()
    data = plistlib.loads(plist_path.read_bytes())
    args = data["ProgramArguments"]
    assert data["Label"] == "com.example.ametrine.test"
    assert any(a.endswith("production_runner.py") for a in args)
    assert "--reload" not in args
    assert not any(a == "--workers" or a.startswith("--workers=") for a in args)
    assert args[args.index("--port") + 1] == "3999"
    assert data["EnvironmentVariables"]["AMETRINE_ENV"] == "production"
    assert data["EnvironmentVariables"]["AMETRINE_SERVE_FRONTEND"] == "1"
    assert "3999" in data["EnvironmentVariables"]["AMETRINE_BUILD_GATEWAY_BASE"]
    assert data["KeepAlive"] is True and data["RunAtLoad"] is True
    calls = fake_log.read_text().splitlines()
    assert any(line.startswith("bootstrap gui/") and str(plist_path) in line for line in calls)
    if shutil.which("plutil"):
        lint = subprocess.run(["plutil", "-lint", str(plist_path)], capture_output=True, text=True)
        assert lint.returncode == 0, lint.stderr

    restart = subprocess.run(["bash", script, "restart"], env=env, capture_output=True, text=True)
    assert restart.returncode == 0, restart.stderr
    assert any("kickstart -k gui/" in line for line in fake_log.read_text().splitlines())

    uninstall = subprocess.run(["bash", script, "uninstall"], env=env, capture_output=True, text=True)
    assert uninstall.returncode == 0, uninstall.stderr
    assert not plist_path.exists()
    assert any(line.startswith("bootout gui/") for line in fake_log.read_text().splitlines())


def test_health_probe_returns_degraded_without_blocking_on_milvus(monkeypatch):
    import main as backend_main

    class FakeDb:
        async def execute(self, _stmt):
            return None

    class FailingRedis:
        def __init__(self, *args, **kwargs):
            pass

        def ping(self):
            raise ConnectionError("redis down")

        def close(self):
            pass

    def fail_milvus(*args, **kwargs):
        raise ConnectionRefusedError("milvus down")

    monkeypatch.setattr(backend_main, "Redis", FailingRedis)
    monkeypatch.setattr(backend_main.socket, "create_connection", fail_milvus)
    status = asyncio.run(backend_main.health(FakeDb()))
    assert status["status"] == "degraded"
    assert status["services"]["postgres"] == "ok"
    assert status["services"]["redis"].startswith("error:")
    assert status["services"]["milvus"].startswith("error:")
    assert status["version"] and status["worker"] == "single"
