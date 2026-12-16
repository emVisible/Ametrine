"""真实外层沙箱 + 真实 dsh + 生产 overlay 的集成测试。

复审实测过一次生产事故：`EngineSupervisor._session_overlay()` 把 overlay 写在
`DSH_HOME/runtime/session-<sid>/overlay.yml`，而 Seatbelt 策略只有当前用户
DSH_HOME 的白名单，overlay 被 deny home 挡住，真实 wrapper 下 `dsh --patch` 直接 EPERM。
这个测试不 mock sandbox 也不 mock dsh：用 `runtime_sandbox.wrap_command` 启动真实
dsh、加载生产 `_session_overlay` 写出的 overlay，并通过一个假 OpenAI 兼容网关完成
一次 turn。缺少 Seatbelt 或锁定版本 dsh 时跳过（不伪装通过）。
"""

from __future__ import annotations

import json
import os
import select
import shutil
import subprocess
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from src.build import lock, runtime_sandbox
from src.build.dsh import EngineSupervisor
from src.build.gateway import GatewayGrant


class _FakeGateway:
    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.lock = threading.Lock()
        outer = self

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
                    self._json(
                        200,
                        {"object": "list", "data": [{"id": "ametrine-build", "object": "model"}]},
                    )
                    return
                self._json(404, {"error": "not found"})

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                payload = json.loads(self.rfile.read(length) or b"{}")
                
                with outer.lock:
                    outer.requests.append(
                        {
                            "path": self.path,
                            "auth": self.headers.get("Authorization") or "",
                            "payload": payload,
                        }
                    )
                text = "wrapped pong from fake model"
                if not payload.get("stream"):
                    self._json(
                        200,
                        {
                            "id": "chatcmpl-wrapped",
                            "object": "chat.completion",
                            "created": int(time.time()),
                            "model": payload.get("model") or "ametrine-build",
                            "choices": [
                                {
                                    "index": 0,
                                    "message": {"role": "assistant", "content": text},
                                    "finish_reason": "stop",
                                }
                            ],
                            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
                        },
                    )
                    return
                self._stream(text, payload.get("model") or "ametrine-build")

            def _chunk(self, delta: dict | None, finish: str | None, model: str) -> dict:
                return {
                    "id": "chatcmpl-wrapped",
                    "object": "chat.completion.chunk",
                    "created": int(time.time()),
                    "model": model,
                    "choices": []
                    if delta is None
                    else [{"index": 0, "delta": delta, "finish_reason": finish}],
                }

            def _stream(self, text: str, model: str) -> None:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                for delta, finish in (
                    ({"role": "assistant", "content": ""}, None),
                    ({"content": text}, None),
                    ({}, "stop"),
                ):
                    self.wfile.write(
                        ("data: " + json.dumps(self._chunk(delta, finish, model)) + "\n\n").encode()
                    )
                    self.wfile.flush()
                usage_chunk = self._chunk(None, None, model)
                usage_chunk["usage"] = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
                self.wfile.write(("data: " + json.dumps(usage_chunk) + "\n\n").encode())
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class _RpcClient:
    def __init__(self, proc: subprocess.Popen) -> None:
        self.proc = proc
        self.stderr_lines: list[str] = []
        self.notifications: list[dict] = []
        self._next_id = 0
        threading.Thread(target=self._pump_stderr, daemon=True).start()

    def _pump_stderr(self) -> None:
        assert self.proc.stderr is not None
        for line in self.proc.stderr:
            self.stderr_lines.append(line.rstrip())

    def _send(self, obj: dict) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(obj) + "\n")
        self.proc.stdin.flush()

    def _read(self, timeout: float) -> dict:
        deadline = time.time() + timeout
        assert self.proc.stdout is not None
        fd = self.proc.stdout.fileno()
        while True:
            remaining = deadline - time.time()
            if remaining <= 0:
                raise TimeoutError(
                    "dsh stdout read timeout; stderr=" + "\n".join(self.stderr_lines[-30:])
                )
            ready, _, _ = select.select([fd], [], [], min(remaining, 0.5))
            if not ready:
                if self.proc.poll() is not None and not select.select([fd], [], [], 0)[0]:
                    raise RuntimeError(
                        f"dsh exited rc={self.proc.poll()} stderr=" + "\n".join(self.stderr_lines[-30:])
                    )
                continue
            line = self.proc.stdout.readline()
            if not line:
                raise RuntimeError("dsh stdout EOF; stderr=" + "\n".join(self.stderr_lines[-30:]))
            line = line.strip()
            if line:
                return json.loads(line)

    def _handle_server_request(self, msg: dict) -> None:
        method = msg.get("method")
        if method == "user-question/ask":
            result = {"answers": []}
        elif method == "approval/request":
            result = {"outcome": "rejected"}
        else:
            self._send(
                {
                    "jsonrpc": "2.0",
                    "id": msg["id"],
                    "error": {"code": -32601, "message": "unknown method"},
                }
            )
            return
        self._send({"jsonrpc": "2.0", "id": msg["id"], "result": result})

    def rpc(self, method: str, params: dict | None = None, *, timeout: float = 90.0):
        self._next_id += 1
        rid = self._next_id
        msg: dict = {"jsonrpc": "2.0", "id": rid, "method": method}
        if params is not None:
            msg["params"] = params
        self._send(msg)
        while True:
            incoming = self._read(timeout)
            if "id" in incoming and "method" in incoming:
                self._handle_server_request(incoming)
            elif "id" in incoming and "method" not in incoming:
                if incoming["id"] == rid:
                    if "error" in incoming:
                        raise RuntimeError(f"{method} failed: {incoming['error']}")
                    return incoming.get("result")
            elif "method" in incoming:
                self.notifications.append(incoming)

    def shutdown(self) -> None:
        try:
            self.rpc("shutdown", timeout=15)
        except Exception:  # noqa: BLE001
            pass
        try:
            self.proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=5)


def _event_texts(events: list[dict]) -> str:
    out: list[str] = []
    for ev in events:
        if ev.get("type") != "assistant/message":
            continue
        msg = (ev.get("data") or {}).get("message") or {}
        for block in msg.get("content") or []:
            if isinstance(block, dict) and block.get("type") == "text":
                out.append(str(block.get("text") or ""))
    return "".join(out)


def test_real_wrapped_dsh_loads_production_overlay_and_runs_turn(monkeypatch):
    if runtime_sandbox.platform_kind() != "seatbelt":
        pytest.skip("需要 macOS Seatbelt 外层沙箱（Linux/WSL2 已明确不支持）")
    binary = lock.runtime_bin()
    if not binary.exists():
        pytest.skip(f"缺少 dsh runtime：{binary}")
    active_profile = lock.profile_active()
    if not (lock.profile_dir(active_profile) / "package.json").exists():
        pytest.skip(f"缺少已安装 profile：{active_profile}")

    uid = 800000 + (int(uuid.uuid4().hex[:6], 16) % 100000)
    sid = str(uuid.uuid4())
    workspace = Path(os.environ.get("TMPDIR", "/tmp")) / f"ametrine-wrapped-{sid}"
    workspace.mkdir(parents=True, exist_ok=True)
    gateway = _FakeGateway()
    overlay = None
    user_home = lock.user_dsh_home(uid)
    build_home = lock.user_build_home(uid)
    tmp_dir = lock.user_tmp(uid)
    proc: subprocess.Popen | None = None
    try:
        monkeypatch.setenv(
            "AMETRINE_BUILD_GATEWAY_BASE",
            f"http://127.0.0.1:{gateway.port}/api/build/gateway/v1",
        )
        supervisor = EngineSupervisor()
        # 生产路径：overlay 写在 lock.runtimes_root()/session-<sid>/overlay.yml，
        # 位于 deny home 之下；只有把当前会话目录放进 policy 白名单才能读到。
        overlay = supervisor._session_overlay(sid, "build")
        policy = runtime_sandbox.SandboxPolicy.for_user(
            uid, workspace, user_home, overlay_dir=overlay.parent
        )
        grant = GatewayGrant(token="wrapped-token", user_id=uid, tenant_id=1, session_id=sid)
        env = supervisor._runtime_env(grant, None, None)

        dump_argv = runtime_sandbox.wrap_command(
            [
                str(binary),
                "--profile",
                active_profile,
                "--patch",
                str(overlay),
                "--dump-config",
            ],
            policy,
        )
        dump = subprocess.run(
            dump_argv,
            cwd=str(workspace),
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert dump.returncode == 0, (dump.stderr or dump.stdout)[-1200:]
        assert "workspace-write" in dump.stdout
        assert "llm-pi-ai-ametrine" in dump.stdout

        argv = runtime_sandbox.wrap_command(
            [str(binary), "--profile", active_profile, "--patch", str(overlay)],
            policy,
        )
        proc = subprocess.Popen(
            argv,
            cwd=str(workspace),
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        client = _RpcClient(proc)
        client.rpc(
            "initialize",
            {
                "cwd": str(workspace),
                "provider": "ametrine",
                "model": "ametrine-build",
                "approvalRequests": True,
                "capabilities": {"userQuestions": True},
            },
            timeout=60,
        )
        client.notifications.clear()
        client.rpc(
            "session/prompt",
            {"sessionId": sid, "contentBlocks": [{"type": "text", "text": "say hi"}]},
            timeout=60,
        )
        client.rpc("session/wait", {"sessionId": sid}, timeout=90)
        events = [
            n["params"]["event"]
            for n in client.notifications
            if n.get("method") == "session.event"
            and n.get("params", {}).get("sessionId") == sid
        ]
        assert "wrapped pong from fake model" in _event_texts(events), _event_texts(events)
        assert gateway.requests, "dsh 没有请求假网关"
        first = gateway.requests[0]
        assert first["auth"] == "Bearer wrapped-token"
        assert first["payload"].get("model") == "ametrine-build"
        assert first["payload"].get("stream") is True
        client.shutdown()
    finally:
        if proc is not None and proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
        gateway.close()
        if overlay is not None:
            shutil.rmtree(overlay.parent, ignore_errors=True)
        shutil.rmtree(workspace, ignore_errors=True)
        shutil.rmtree(user_home, ignore_errors=True)
        shutil.rmtree(build_home, ignore_errors=True)
        shutil.rmtree(tmp_dir, ignore_errors=True)
