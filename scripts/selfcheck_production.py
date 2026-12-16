#!/usr/bin/env python3
"""隔离生产自检：临时库 + 假原生 provider + production_runner 完成一次真实 Build turn。

不碰现有数据库、不读取或写入现有项目；临时用户使用固定 smoker id (99999)，
运行结束清理临时库、临时目录、该 smoker 的 build/dsh home 与本次 session overlay。

用法：
    apps/backend/.venv/bin/python scripts/selfcheck_production.py

需要：PostgreSQL 可连（沿用 apps/backend/.env 的 POSTGRE_ADDR 账号）、
锁定版本 dsh runtime、macOS Seatbelt（Linux 不支持 Build）、前端 dist 已构建。
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "apps" / "backend"
sys.path.insert(0, str(BACKEND))

USER_ID = 99999
PASSWORD = "SmokePass123!"
PONG = "production smoke pong"


class FakeProvider:
    def __init__(self) -> None:
        outer = self
        self.requests: list[dict] = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                return

            def _json(self, status: int, body: dict) -> None:
                raw = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                if self.path.endswith("/models"):
                    self._json(200, {"object": "list", "data": [{"id": "fake-build", "object": "model"}]})
                else:
                    self._json(404, {"error": "not found"})

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                payload = json.loads(self.rfile.read(length) or b"{}")
                outer.requests.append(
                    {"path": self.path, "auth": self.headers.get("Authorization") or "", "payload": payload}
                )
                model = payload.get("model") or "fake-build"
                if not payload.get("stream"):
                    self._json(
                        200,
                        {
                            "id": "chatcmpl-prod-smoke",
                            "object": "chat.completion",
                            "created": int(time.time()),
                            "model": model,
                            "choices": [
                                {"index": 0, "message": {"role": "assistant", "content": PONG}, "finish_reason": "stop"}
                            ],
                            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
                        },
                    )
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                chunks = [
                    {
                        "id": "chatcmpl-prod-smoke",
                        "object": "chat.completion.chunk",
                        "created": int(time.time()),
                        "model": model,
                        "choices": [{"index": 0, "delta": {"role": "assistant", "content": PONG}, "finish_reason": None}],
                    },
                    {
                        "id": "chatcmpl-prod-smoke",
                        "object": "chat.completion.chunk",
                        "created": int(time.time()),
                        "model": model,
                        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
                    },
                ]
                for chunk in chunks:
                    self.wfile.write(("data: " + json.dumps(chunk) + "\n\n").encode())
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
                self.close_connection = True

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _db_env(url) -> dict[str, str]:
    env = os.environ.copy()
    if url.password:
        env["PGPASSWORD"] = str(url.password)
    return env


def _pq_args(url, *, database: str | None = None) -> list[str]:
    args = ["--host", url.host or "localhost"]
    if url.port:
        args += ["--port", str(url.port)]
    if url.username:
        args += ["--username", str(url.username)]
    if database:
        args += ["--dbname", database]
    return args


def _unwrap(resp: httpx.Response):
    resp.raise_for_status()
    body = resp.json()
    if isinstance(body, dict) and body.get("code") == 200 and "data" in body:
        return body["data"]
    return body


async def _seed_smoker(dsn: str, provider_base: str, user_name: str) -> None:
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    from src.utils.security import hash as hash_password

    engine = create_async_engine(dsn)
    try:
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    'INSERT INTO "user" (id, name, email, password, role_id, is_active, token_version) '
                    "VALUES (:id, :name, :email, :password, 3, true, 0)"
                ),
                {
                    "id": USER_ID,
                    "name": user_name,
                    "email": f"{user_name}@example.local",
                    "password": hash_password(PASSWORD),
                },
            )
            pid = (
                await conn.execute(
                    text(
                        "INSERT INTO inference_provider "
                        "(name, kind, base_url, enabled, extra, credential_hint, credential_key_version, created_by) "
                        "VALUES (:name, 'openai_compatible', :base, true, CAST(:extra AS jsonb), '', 1, :uid) RETURNING id"
                    ),
                    {
                        "name": f"Fake Native {user_name}",
                        "base": provider_base,
                        "extra": json.dumps(
                            {
                                "local": True,
                                "model_info": {
                                    "fake-build": {
                                        "context_window": 32768,
                                        "max_tokens": 4096,
                                        "native_tools": True,
                                    }
                                },
                            }
                        ),
                        "uid": USER_ID,
                    },
                )
            ).scalar_one()
            await conn.execute(
                text(
                    "INSERT INTO inference_role_binding "
                    "(role, mode, model_uid, model_name, provider_id, params, updated_by) "
                    "VALUES ('build', 'local', 'fake-build', 'fake-build', :pid, '{}'::jsonb, :uid)"
                ),
                {"pid": pid, "uid": USER_ID},
            )
    finally:
        await engine.dispose()


def main() -> int:
    from sqlalchemy import make_url

    from src.config import postgre_addr

    base_url = make_url(postgre_addr)
    suffix = uuid.uuid4().hex[:8]
    db_name = f"ametrine_prod_smoke_{suffix}"
    temp_dsn = base_url.set(database=db_name).render_as_string(hide_password=False)
    user_name = f"smoke_{suffix}"
    provider = FakeProvider()
    runner = None
    tmp = Path(tempfile.mkdtemp(prefix="ametrine-prod-smoke-"))
    created_sids: list[str] = []
    db_created = False
    try:
        dbenv = _db_env(base_url)
        created = subprocess.run(
            ["createdb", *_pq_args(base_url), db_name],
            env=dbenv, capture_output=True, text=True, timeout=30,
        )
        if created.returncode != 0:
            print(f"FAIL：createdb 失败：{created.stderr.strip()[:300]}")
            return 1
        db_created = True
        ext = subprocess.run(
            ["psql", *_pq_args(base_url, database=db_name), "-c", "CREATE EXTENSION IF NOT EXISTS pg_trgm"],
            env=dbenv, capture_output=True, text=True, timeout=30,
        )
        if ext.returncode != 0:
            print(f"FAIL：创建 pg_trgm 扩展失败：{ext.stderr.strip()[:300]}")
            return 1
        init = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "init_db.py")],
            cwd=str(ROOT), env={**os.environ, "POSTGRE_ADDR": temp_dsn},
            capture_output=True, text=True, timeout=90,
        )
        if init.returncode != 0:
            print(f"FAIL：临时库初始化失败：{init.stderr.strip()[-300:]}")
            return 1
        asyncio.run(_seed_smoker(temp_dsn, provider.base_url(), user_name))

        port = _free_port()
        env = {
            **os.environ,
            "POSTGRE_ADDR": temp_dsn,
            "AMETRINE_SINGLE_WORKER_LOCK": str(tmp / "backend.lock"),
            "AMETRINE_RUN_DIR": str(tmp / "run"),
            "AMETRINE_FRONTEND_DIST": str(ROOT / "apps" / "frontend" / "dist"),
        }
        if not (ROOT / "apps" / "frontend" / "dist" / "index.html").is_file():
            print("FAIL：缺少前端构建产物，先 cd apps/frontend && pnpm build")
            return 1
        runner = subprocess.Popen(
            [
                sys.executable,
                str(ROOT / "scripts" / "production_runner.py"),
                "--host", "127.0.0.1",
                "--port", str(port),
                "--log-file", str(tmp / "backend.log"),
                "--max-bytes", "50000",
                "--backups", "2",
            ],
            cwd=str(ROOT), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        base = f"http://127.0.0.1:{port}"
        client = httpx.Client(base_url=base, timeout=30.0, trust_env=False)
        health = None
        for _ in range(80):
            try:
                response = client.get("/health")
                if response.status_code == 200:
                    health = response.json().get("data", response.json())
                    break
            except Exception:
                pass
            time.sleep(0.5)
        if health is None:
            print("FAIL：生产服务 /health 未在 40s 内返回 200")
            print((tmp / "backend.log").read_text(errors="replace")[-2000:])
            return 1
        assert health.get("mode") == "production" and health.get("worker") == "single", health
        page = client.get("/")
        assert page.status_code == 200 and 'id="root"' in page.text, "生产页面未托管前端构建产物"

        login = client.post("/api/auth", data={"username": user_name, "password": PASSWORD})
        login.raise_for_status()
        token = login.json()["access_token"]
        client.headers.update({"Authorization": f"Bearer {token}"})
        workspaces = _unwrap(client.get("/api/build/workspaces"))
        assert workspaces, "默认工作区未创建"
        models = _unwrap(client.get("/api/build/models"))
        assert models.get("bound") and models.get("models"), f"build 模型未绑定：{models}"
        session = _unwrap(client.post("/api/build/sessions", json={"workspace_id": workspaces[0]["id"], "title": "prod smoke"}))
        sid = session["id"]
        created_sids.append(sid)
        sent = client.post(f"/api/build/sessions/{sid}/messages", json={"text": f"请只回复 {PONG}"})
        if sent.status_code != 200:
            print(f"FAIL：发送 Build 提示失败 HTTP {sent.status_code}：{sent.text[:300]}")
            print((tmp / "backend.log").read_text(errors="replace")[-2500:])
            return 1
        final = None
        for _ in range(180):
            detail = _unwrap(client.get(f"/api/build/sessions/{sid}", params={"limit": 200}))
            current = detail["session"]
            if current["status"] == "idle" and PONG in (current.get("last_message") or ""):
                final = detail
                break
            if current["status"] in ("failed", "cancelled"):
                print(f"FAIL：Build 会话结束于 {current['status']}：{current}")
                return 1
            time.sleep(0.5)
        if final is None:
            print("FAIL：90s 内未收到 Build 回复")
            print((tmp / "backend.log").read_text(errors="replace")[-2500:])
            return 1
        events = final.get("events") or []
        assert any(e.get("type") == "assistant/message" and PONG in str(e.get("data")) for e in events)
        assert any(e.get("type") == "turn/end" for e in events)
        assert provider.requests and provider.requests[0]["path"] == "/v1/chat/completions"
        print(
            "OK：生产服务自检通过（/health 200、生产页面 200、真实 Build turn 回复 "
            f"「{PONG}」；events={len(events)}，provider 请求={len(provider.requests)}）"
        )
        return 0
    except Exception as exc:  # noqa: BLE001
        print(f"FAIL：{type(exc).__name__}: {exc}")
        log = tmp / "backend.log"
        if log.is_file():
            print(log.read_text(errors="replace")[-2500:])
        return 1
    finally:
        if runner is not None:
            runner.send_signal(signal.SIGTERM)
            try:
                runner.wait(timeout=25)
            except subprocess.TimeoutExpired:
                runner.kill()
        provider.stop()
        if db_created:
            subprocess.run(
                ["dropdb", "--if-exists", "--force", *_pq_args(base_url), db_name],
                env=_db_env(base_url), capture_output=True, timeout=30,
            )
        shutil.rmtree(tmp, ignore_errors=True)
        for path in (
            Path.home() / ".ametrine" / "dsh" / "home" / "users" / f"u{USER_ID}",
            Path.home() / ".ametrine" / "build" / "home" / f"u{USER_ID}",
            Path.home() / ".ametrine" / "build" / "projects" / f"u{USER_ID}-default",
        ):
            shutil.rmtree(path, ignore_errors=True)
        runtime_root = Path.home() / ".ametrine" / "dsh" / "home" / "runtime"
        for sid in created_sids:
            target = runtime_root / f"session-{sid}"
            if target.is_dir():
                shutil.rmtree(target, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
