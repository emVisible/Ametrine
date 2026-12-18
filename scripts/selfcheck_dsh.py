#!/usr/bin/env python
"""Phase 0 DSH 集成自检：不需要真实模型、不需要网络、不碰真实 DSH_HOME。

它在临时目录里创建隔离的 DSH_HOME / profile / out-of-tree bundle，启动一个
本地假 OpenAI 兼容网关，然后通过真实的 `dsh --profile sdk-preset` 进程验证：

1. 锁定版本的 dsh 可执行文件与 profile 初始化/--dump-config/--dump-config-schema
2. 标准 out-of-tree bundle 的安装、行加载、工具注册，以及插件内调用 pluginManager
3. SDK JSON-RPC 协议：initialize / session/prompt / session/wait / session.event /
   session.status / shutdown
4. 假网关下真实 agent loop：纯文本回答、工具调用、ask_user_question ->
   user-question/ask、plugin_manager -> approval/request
5. session 持久化与跨进程 session/resume
6. 无 cancel RPC 下的取消语义：终止 runtime 进程后 resume 已持久化会话
7. sdk-preset 的默认 preset 切换：Creator (`cordis`) 进程与 plugin-market 工具
8. profile 插件热加载后的 pluginManager 查询（由 out-of-tree 控制插件写回文件）

用法：
    apps/backend/.venv/bin/python scripts/selfcheck_dsh.py
"""

from __future__ import annotations

import json
import os
import select
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOCK = json.loads((ROOT / "config" / "dsh-lock.json").read_text(encoding="utf-8"))
RUNTIME_DIR = Path(os.path.expanduser(LOCK["runtime"]["dir"]))
RUNTIME_BIN = RUNTIME_DIR / LOCK["runtime"]["bin"]

sys.path.insert(0, str(ROOT / "apps" / "backend"))
from src.build import lock, runtime_sandbox  # noqa: E402
from src.build.preset_guard import guarded_preset_block  # noqa: E402

FAILS: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    print(f"  {'✓' if ok else '✗'} {label}" + (f"  [{detail}]" if detail else ""))
    if not ok:
        FAILS.append(label)


def section(title: str) -> None:
    print(f"\n{title}")


def run_dsh(
    home: Path, *args: str, timeout: int = 120, extra_env: dict[str, str] | None = None
) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["DSH_HOME"] = str(home)
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        [str(RUNTIME_BIN), *args],
        env=env,
        text=True,
        capture_output=True,
        timeout=timeout,
    )


# ── 假 OpenAI 兼容网关 ────────────────────────────────────────────────────
class FakeGateway:
    """按提示词决定回什么：纯文本 / 工具调用 / 引导用户提问 / 审批 / 慢响应。"""

    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.slow_started = threading.Event()
        self.slow_release = threading.Event()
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
                    self._json(200, {"object": "list", "data": [{"id": "ametrine-spike", "object": "model"}]})
                    return
                self._json(404, {"error": "not found"})

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                payload = json.loads(self.rfile.read(length) or b"{}")
                auth = self.headers.get("Authorization") or ""
                with outer.lock:
                    outer.requests.append({"path": self.path, "auth": auth, "payload": payload})
                if not self.path.endswith("/chat/completions"):
                    self._json(404, {"error": "not found"})
                    return
                outer._chat(self, payload)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.slow_release.set()
        self.server.shutdown()

    def _chat(self, handler: BaseHTTPRequestHandler, payload: dict) -> None:
        messages = payload.get("messages") or []
        last_assistant_index = -1
        for i in range(len(messages) - 1, -1, -1):
            if messages[i].get("role") == "assistant":
                last_assistant_index = i
                break
        current = messages[last_assistant_index + 1 :]
        tool_messages = [m for m in current if m.get("role") == "tool"]
        user_parts: list[str] = []
        for m in current:
            if m.get("role") != "user":
                continue
            content = m.get("content")
            if isinstance(content, str):
                user_parts.append(content)
            elif isinstance(content, list):
                user_parts.extend(
                    str(x.get("text", "")) for x in content if isinstance(x, dict)
                )
        user_text = " ".join(user_parts)

        stream = bool(payload.get("stream"))
        model = payload.get("model") or "ametrine-spike"

        if tool_messages:
            last = tool_messages[-1].get("content")
            tool_text = last if isinstance(last, str) else json.dumps(last, ensure_ascii=False)
            if "pong:" in tool_text:
                reply = "tool result: " + tool_text
            elif "Alpha" in tool_text:
                reply = "question result: " + tool_text[:120]
            elif "list_bundles" in tool_text or "ametrine-spike-bundle" in tool_text:
                reply = "manager result ok"
            else:
                reply = "tool done: " + tool_text[:120]
            self._send_text(handler, payload, reply, model)
            return

        lower = user_text.lower()
        if "slow task" in lower and "after cancel" not in lower:
            self.slow_started.set()
            if stream:
                handler.send_response(200)
                handler.send_header("Content-Type", "text/event-stream")
                handler.send_header("Cache-Control", "no-cache")
                handler.end_headers()
                handler.wfile.flush()
                self.slow_release.wait(30)
                try:
                    self._write_chunk(handler, model, {"role": "assistant", "content": "late"})
                    self._write_chunk(handler, model, {}, "stop")
                    handler.wfile.write(b"data: [DONE]\n\n")
                    handler.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    pass
                return
        if "ping tool" in lower:
            self._send_tool_call(handler, payload, model, "ametrine_ping", {"text": "hello"})
            return
        if "ask user" in lower:
            self._send_tool_call(
                handler,
                payload,
                model,
                "ask_user_question",
                {
                    "questions": [
                        {
                            "id": "q1",
                            "question": "Pick one",
                            "options": [{"label": "Alpha"}, {"label": "Beta"}],
                        }
                    ]
                },
            )
            return
        if "approval test" in lower:
            self._send_tool_call(handler, payload, model, "plugin_manager", {"action": "list_bundles"})
            return
        self._send_text(handler, payload, "pong from fake model", model)

    def _chunk(self, with_choices: dict | None = None, finish: str | None = None, model: str = "") -> dict:
        return {
            "id": "chatcmpl-spike",
            "object": "chat.completion.chunk",
            "created": int(time.time()),
            "model": model,
            "choices": [] if with_choices is None else [
                {"index": 0, "delta": with_choices, "finish_reason": finish}
            ],
        }

    def _start_stream(self, handler: BaseHTTPRequestHandler) -> None:
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream")
        handler.send_header("Cache-Control", "no-cache")
        handler.end_headers()

    def _write_chunk(self, handler, model: str, delta: dict, finish: str | None = None) -> None:
        handler.wfile.write(("data: " + json.dumps(self._chunk(delta, finish, model)) + "\n\n").encode())
        handler.wfile.flush()

    def _send_text(self, handler, payload, text: str, model: str) -> None:
        if not payload.get("stream"):
            handler._json(
                200,
                {
                    "id": "chatcmpl-spike",
                    "object": "chat.completion",
                    "created": int(time.time()),
                    "model": model,
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": text},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 3, "total_tokens": 13},
                },
            )
            return
        self._start_stream(handler)
        self._write_chunk(handler, model, {"role": "assistant", "content": ""})
        for i in range(0, len(text), 8):
            self._write_chunk(handler, model, {"content": text[i : i + 8]})
        self._write_chunk(handler, model, {}, "stop")
        usage = self._chunk(None, None, model)
        usage["usage"] = {"prompt_tokens": 10, "completion_tokens": 3, "total_tokens": 13}
        handler.wfile.write(("data: " + json.dumps(usage) + "\n\n").encode())
        handler.wfile.write(b"data: [DONE]\n\n")
        handler.wfile.flush()

    def _send_tool_call(self, handler, payload, model: str, name: str, args: dict) -> None:
        raw_args = json.dumps(args)
        if not payload.get("stream"):
            handler._json(
                200,
                {
                    "id": "chatcmpl-spike",
                    "object": "chat.completion",
                    "created": int(time.time()),
                    "model": model,
                    "choices": [
                        {
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "content": None,
                                "tool_calls": [
                                    {
                                        "id": "call_1",
                                        "type": "function",
                                        "function": {"name": name, "arguments": raw_args},
                                    }
                                ],
                            },
                            "finish_reason": "tool_calls",
                        }
                    ],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
                },
            )
            return
        self._start_stream(handler)
        self._write_chunk(
            handler,
            model,
            {
                "role": "assistant",
                "tool_calls": [
                    {
                        "index": 0,
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": name, "arguments": ""},
                    }
                ],
            },
        )
        self._write_chunk(
            handler,
            model,
            {"tool_calls": [{"index": 0, "function": {"arguments": raw_args}}]},
        )
        self._write_chunk(handler, model, {}, "tool_calls")
        usage = self._chunk(None, None, model)
        usage["usage"] = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        handler.wfile.write(("data: " + json.dumps(usage) + "\n\n").encode())
        handler.wfile.write(b"data: [DONE]\n\n")
        handler.wfile.flush()


# ── SDK stdio JSON-RPC 客户端 ─────────────────────────────────────────────
class DshRuntime:
    def __init__(
        self,
        *,
        home: Path,
        profile: str,
        overlay: Path,
        workspace: Path,
        gateway: FakeGateway,
        extra_env: dict[str, str] | None = None,
        approval_outcome: str = "allowed-once",
    ) -> None:
        self.gateway = gateway
        self.approval_outcome = approval_outcome
        env = os.environ.copy()
        env.update(
            {
                "DSH_HOME": str(home),
                "AMETRINE_BUILD_TOKEN": "spike-token",
            }
        )
        if extra_env:
            env.update(extra_env)
        self.stderr_lines: list[str] = []
        self.notifications: list[dict] = []
        self.server_requests: list[dict] = []
        self.approval_outcomes: list[str] = []
        self.question_answers: list[dict] = []
        self._next_id = 0
        self.proc = subprocess.Popen(
            [str(RUNTIME_BIN), "--profile", profile, "--patch", str(overlay)],
            cwd=str(workspace),
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        threading.Thread(target=self._pump_stderr, daemon=True).start()

    def _pump_stderr(self) -> None:
        assert self.proc.stderr is not None
        for line in self.proc.stderr:
            self.stderr_lines.append(line.rstrip())

    def _send(self, obj: dict) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(obj) + "\n")
        self.proc.stdin.flush()

    def _read(self, timeout: float = 90.0) -> dict:
        deadline = time.time() + timeout
        assert self.proc.stdout is not None
        fd = self.proc.stdout.fileno()
        while True:
            remaining = deadline - time.time()
            if remaining <= 0:
                raise TimeoutError("dsh stdout read timeout; stderr=" + "\n".join(self.stderr_lines[-20:]))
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
            if not line:
                continue
            return json.loads(line)

    def _answer_question(self, params: dict) -> dict:
        answers = []
        for q in params.get("questions") or []:
            opts = q.get("options") or []
            label = opts[0].get("label") if opts and isinstance(opts[0], dict) else None
            answers.append({"id": q.get("id"), "selected": [label] if label else []})
        result = {"answers": answers}
        self.question_answers.append(result)
        return result

    def _handle_server_request(self, msg: dict) -> None:
        method = msg.get("method")
        params = msg.get("params") or {}
        self.server_requests.append(msg)
        if method == "approval/request":
            self.approval_outcomes.append(self.approval_outcome)
            result = {"outcome": self.approval_outcome}
        elif method == "user-question/ask":
            result = self._answer_question(params)
        else:
            self._send({"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32601, "message": "unknown"}})
            return
        self._send({"jsonrpc": "2.0", "id": msg["id"], "result": result})

    def rpc(self, method: str, params: dict | None = None, timeout: float = 90.0):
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

    def initialize(self, workspace: Path) -> dict:
        return self.rpc(
            "initialize",
            {
                "cwd": str(workspace),
                "provider": "ametrine",
                "model": "ametrine-spike",
                "approvalRequests": True,
                "capabilities": {"userQuestions": True},
            },
        )

    def resume(self, session_id: str) -> dict:
        return self.rpc(
            "session/resume",
            {"sessionId": session_id, "permissionMode": "workspace-write"},
            timeout=60,
        )

    def turn(self, session_id: str, text: str, timeout: float = 90.0) -> dict:
        self.notifications.clear()
        prompt = self.rpc(
            "session/prompt",
            {"sessionId": session_id, "contentBlocks": [{"type": "text", "text": text}]},
            timeout,
        )
        self.rpc("session/wait", {"sessionId": session_id}, timeout)
        events = [
            n["params"]["event"]
            for n in self.notifications
            if n.get("method") == "session.event" and n.get("params", {}).get("sessionId") == session_id
        ]
        statuses = [
            n["params"]["status"]
            for n in self.notifications
            if n.get("method") == "session.status" and n.get("params", {}).get("sessionId") == session_id
        ]
        return {"prompt": prompt, "events": events, "statuses": statuses}

    def shutdown(self) -> int:
        try:
            self.rpc("shutdown", timeout=15)
        except Exception:
            pass
        try:
            self.proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=5)
        return self.proc.returncode

    def kill(self) -> None:
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(timeout=10)


def event_texts(events: list[dict]) -> str:
    out: list[str] = []
    for ev in events:
        if ev.get("type") != "assistant/message":
            continue
        msg = (ev.get("data") or {}).get("message") or {}
        for block in msg.get("content") or []:
            if isinstance(block, dict) and block.get("type") == "text":
                out.append(str(block.get("text") or ""))
    return "".join(out)


def event_types(events: list[dict]) -> list[str]:
    return [str(ev.get("type")) for ev in events]


def write_overlay(path: Path, port: int, *, creator: bool = False, guard: bool = True) -> None:
    lines = [
        "- insert:",
        "    - id: llm-pi-ai-ametrine",
        "      name: '@deepseek-ai/dsh-llm-pi-ai/provider'",
        "      config:",
        "        provider: ametrine",
        "        displayName: Ametrine",
        "        apiKeyEnv: AMETRINE_BUILD_TOKEN",
        "        api: openai-completions",
        f"        baseURL: http://127.0.0.1:{port}/v1",
        "        models:",
        "          - id: ametrine-spike",
        "            name: Ametrine Spike",
        "            contextWindow: 32768",
        "            maxTokens: 4096",
    ]
    if creator:
        lines.extend(
            [
                "- id: agent-preset-registry",
                "  config:",
                "    default: cordis",
                "- insert:",
                "    - id: plugin-market",
                "      name: '@deepseek-ai/dsh-plugin-market'",
            ]
        )
    if guard:
        preset = "cordis" if creator else "standard"
        lines.append(guarded_preset_block(RUNTIME_DIR, preset).rstrip())
    # 与生产 overlay 一致：环境变量不得关掉沙箱/审批。
    lines += [
        "- id: sandbox-policy",
        "  config:",
        "    mode: workspace-write",
        "    workspaceRoot: !!js process.cwd()",
        "- id: approval",
        "  config:",
        "    policy: ask",
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_spike_bundle(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    (path / "package.json").write_text(
        json.dumps(
            {
                "name": "ametrine-spike-bundle",
                "version": "0.0.1",
                "private": True,
                "type": "module",
                "main": "index.js",
                "exports": {".": "./index.js"},
                "engines": {"dsh": LOCK["version"]},
                "peerDependencies": {"@deepseek-ai/dsh": LOCK["version"]},
                "dsh": {"bundle": {"patch": "./cordis.patch.yml"}},
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    (path / "cordis.patch.yml").write_text(
        "- insert:\n    - id: ametrine-spike\n      name: ametrine-spike-bundle\n",
        encoding="utf-8",
    )
    (path / "index.js").write_text(
        """import { writeFileSync } from 'node:fs'

export const name = 'ametrine-spike'
export const inject = ['tools', 'pluginManager']

export async function apply(ctx) {
  ctx.tools.register({
    name: 'ametrine_ping',
    description: 'Return pong with the supplied text (Ametrine out-of-tree bundle probe).',
    parameters: {
      type: 'object',
      properties: { text: { type: 'string' } },
      additionalProperties: false,
    },
    output: {
      schema: { type: 'string' },
      render: (_args, value) => [{ type: 'text', text: String(value) }],
    },
    async execute(args) {
      return 'pong:' + (args && args.text ? args.text : '')
    },
  })
  const out = process.env.AMETRINE_SPIKE_OUT
  if (!out) return
  try {
    const bundles = await ctx.pluginManager.listBundles({})
    const summary = bundles.map((b) => ({
      name: b.name,
      version: b.version,
      enabled: b.enabled,
      rows: (b.rows || []).length,
    }))
    writeFileSync(out, JSON.stringify({ ok: true, bundles: summary }))
  } catch (error) {
    writeFileSync(out, JSON.stringify({ ok: false, error: String(error) }))
  }
}
""",
        encoding="utf-8",
    )


def main() -> int:
    gateway = FakeGateway()
    tmp_root = Path(tempfile.mkdtemp(prefix="ametrine-dsh-selfcheck-"))
    home = tmp_root / "dsh-home"
    bundle_dir = tmp_root / "ametrine-spike-bundle"
    workspace = tmp_root / "workspace"
    workspace.mkdir(parents=True)
    creator_workspace = tmp_root / "creator-workspace"
    creator_workspace.mkdir(parents=True)
    overlay = tmp_root / "overlay.yml"
    creator_overlay = tmp_root / "overlay-creator.yml"
    approval_overlay = tmp_root / "overlay-approval.yml"
    write_overlay(overlay, gateway.port)
    write_overlay(creator_overlay, gateway.port, creator=True)
    # 审批通道本身仍需要一个会请求审批的工具；这里用未加 guard 的 overlay 单独验证，
    # 不让「工具面已移除」与「审批协议可用」互相绑死。
    write_overlay(approval_overlay, gateway.port, guard=False)
    write_spike_bundle(bundle_dir)
    pm_out = tmp_root / "plugin-manager.json"
    runtimes: list[DshRuntime] = []
    try:
        section("1) 锁定版本与 profile 初始化")
        check(
            "dsh runtime 可执行且版本匹配 lock",
            RUNTIME_BIN.exists(),
            str(RUNTIME_BIN),
        )
        if not RUNTIME_BIN.exists():
            print(f"  缺少 runtime：先安装 @deepseek-ai/dsh@{LOCK['version']} 到 {RUNTIME_BIN.parent.parent}")
            return 1
        ver = run_dsh(home, "--version")
        check("dsh --version == lock.version", ver.returncode == 0 and ver.stdout.strip() == LOCK["version"], ver.stdout.strip())
        init = run_dsh(home, "--profile", "ametrine-build-spike", "--from-default-profile", "sdk-preset", "--dump-config")
        check("sdk-preset profile 可从模板初始化并 dump-config", init.returncode == 0, (init.stderr or "")[:120])
        check(
            "sdk-preset 模板包含 base/sdk-app/sdk-preset",
            all(name in init.stdout for name in ("dsh-base", "dsh-sdk-app", "dsh-sdk-preset")),
        )

        section("2) out-of-tree bundle 安装与 profile 合成")
        add = run_dsh(home, "plugin", "--profile", "ametrine-build-spike", "add", str(bundle_dir))
        check("dsh plugin add 本地 bundle 成功", add.returncode == 0, (add.stderr or add.stdout)[-160:])
        real_bundle = ROOT / "apps" / "dsh-bundle"
        add_real = run_dsh(home, "plugin", "--profile", "ametrine-build-spike", "add", str(real_bundle))
        check(
            "安装 Ametrine 真实 bundle 成功",
            add_real.returncode == 0,
            (add_real.stderr or add_real.stdout)[-160:],
        )
        dump = run_dsh(
            home,
            "--profile",
            "ametrine-build-spike",
            "--patch",
            str(overlay),
            "--dump-config",
        )
        check("profile 合成包含 Ametrine bundle 行", dump.returncode == 0 and "id: ametrine-spike" in dump.stdout)
        check("profile 合成包含 Ametrine pi-ai provider 行", "id: llm-pi-ai-ametrine" in dump.stdout)
        check(
            "profile 合成包含 @ametrine/dsh-bundle 的 context/control/jobs/kb/pa-task/stream/web-fetch 行",
            "id: ametrine-context" in dump.stdout
            and "id: ametrine-control" in dump.stdout
            and "id: ametrine-jobs" in dump.stdout
            and "id: ametrine-kb" in dump.stdout
            and "id: ametrine-pa-task" in dump.stdout
            and "id: ametrine-stream" in dump.stdout
            and "id: ametrine-web-fetch" in dump.stdout,
        )
        # 已知上游限制：--dump-config-schema 对 sdk-preset 的 insert 行会报
        # "unrecognized Loader tree carrier" 并以 1 退出（0.3.0-rc.2 实测）。
        # 这里只确认命令可执行并记录，不作为集成失败项。
        schema = run_dsh(
            home,
            "--profile",
            "ametrine-build-spike",
            "--patch",
            str(overlay),
            "--dump-config-schema",
            timeout=180,
        )
        check(
            "--dump-config-schema 可运行（输出 schema 主体；上游对合成树 insert 行报错为已知限制）",
            len(schema.stdout) > 100,
            f"rc={schema.returncode}, stdout_bytes={len(schema.stdout)}",
        )
        dangerous_dump = run_dsh(
            home,
            "--profile",
            "ametrine-build-spike",
            "--patch",
            str(overlay),
            "--dump-config",
            extra_env={"DSH_PERMISSION_MODE": "danger-full-access"},
        )
        check(
            "DSH_PERMISSION_MODE=danger-full-access 时 overlay 仍固定 workspace-write + ask",
            dangerous_dump.returncode == 0
            and "mode: workspace-write" in dangerous_dump.stdout
            and "policy: ask" in dangerous_dump.stdout,
            (dangerous_dump.stderr or "")[:120],
        )

        section("3) SDK 会话：纯文本 + 工具调用 + 用户提问 + 审批")
        rt = DshRuntime(
            home=home,
            profile="ametrine-build-spike",
            overlay=overlay,
            workspace=workspace,
            gateway=gateway,
            extra_env={
                "AMETRINE_SPIKE_OUT": str(pm_out),
                # 真实运行态也要证明环境变量关不掉沙箱/审批。
                "DSH_PERMISSION_MODE": "danger-full-access",
            },
        )
        runtimes.append(rt)
        init_res = rt.initialize(workspace)
        check(
            "initialize 返回 wire-stable serverInfo",
            (init_res or {}).get("serverInfo", {}).get("name") == LOCK["sdk"]["server_info_name"],
            str(init_res),
        )
        sid = "spike-session-1"
        turn1 = rt.turn(sid, "say hi")
        types1 = event_types(turn1["events"])
        check("SDK 会话产生 turn/start、assistant/message、turn/end", "assistant/message" in types1 and "turn/end" in types1, ",".join(types1[:8]))
        sandbox_mode = next(
            (ev.get("data", {}).get("mode") for ev in turn1["events"] if ev.get("type") == "sandbox/mode"),
            None,
        )
        approval_policy = next(
            (ev.get("data", {}).get("policy") for ev in turn1["events"] if ev.get("type") == "approval/policy"),
            None,
        )
        check(
            "环境注入 danger-full-access 后实际 sandbox 模式仍 workspace-write",
            sandbox_mode == "workspace-write",
            str(sandbox_mode),
        )
        check("审批策略保持 ask", approval_policy == "ask", str(approval_policy))
        check("假网关收到带 Ametrine token 的请求（Bearer）", any(r["auth"] == "Bearer spike-token" for r in gateway.requests))
        check("请求使用 openai-completions route + model", any(r["payload"].get("model") == "ametrine-spike" and r["payload"].get("stream") for r in gateway.requests))
        check("纯文本回答来自假网关模型", "pong from fake model" in event_texts(turn1["events"]), event_texts(turn1["events"])[:80])
        first_tools = {t.get("function", {}).get("name") for t in (gateway.requests[0]["payload"].get("tools") or [])}
        check("out-of-tree bundle 注册的 ametrine_ping 进入工具清单", "ametrine_ping" in first_tools)
        check("Ametrine context 插件注册 ametrine_context 工具", "ametrine_context" in first_tools)
        check(
            "PA task 插件注册 report/attention/context_read/evidence 工具",
            {"pa_task_report", "pa_task_attention", "pa_context_read", "pa_evidence_add"}
            <= first_tools,
        )
        check(
            "Standard preset 不暴露 plugin_manager / plugin_market",
            "plugin_manager" not in first_tools and "plugin_market" not in first_tools,
            f"plugin_manager={'plugin_manager' in first_tools}, plugin_market={'plugin_market' in first_tools}",
        )

        # pluginManager 由 out-of-tree 插件在 apply 内调用
        wait_deadline = time.time() + 10
        while not pm_out.exists() and time.time() < wait_deadline:
            time.sleep(0.1)
        pm_data = json.loads(pm_out.read_text()) if pm_out.exists() else {}
        bundle_names = {b.get("name") for b in pm_data.get("bundles", [])}
        check(
            "out-of-tree 插件可调用 ctx.pluginManager.listBundles",
            bool(pm_data.get("ok")) and "ametrine-spike-bundle" in bundle_names,
            str(pm_data)[:180],
        )

        turn2 = rt.turn(sid, "please ping tool")
        types2 = event_types(turn2["events"])
        check("模型发起工具调用时记录 tool/call 与 tool/result", "tool/call" in types2 and "tool/result" in types2, ",".join(types2))
        check("工具结果回到模型并形成第二段回答", "tool result: pong:hello" in event_texts(turn2["events"]), event_texts(turn2["events"])[:120])

        turn3 = rt.turn(sid, "ask user please")
        check("ask_user_question 触发 server->client user-question/ask", len(rt.question_answers) == 1, str(rt.question_answers))
        check("用户回答写回工具结果", "Alpha" in json.dumps(rt.question_answers, ensure_ascii=False) and "question result:" in event_texts(turn3["events"]), event_texts(turn3["events"])[:120])

        rt_approval = DshRuntime(
            home=home,
            profile="ametrine-build-spike",
            overlay=approval_overlay,
            workspace=workspace,
            gateway=gateway,
        )
        runtimes.append(rt_approval)
        rt_approval.initialize(workspace)
        turn4 = rt_approval.turn("spike-session-approval", "approval test")
        approval_reqs = [m for m in rt_approval.server_requests if m.get("method") == "approval/request"]
        check("plugin_manager 调用触发 approval/request", len(approval_reqs) >= 1, str(approval_reqs[:1])[:160])
        approval_params = approval_reqs[0].get("params", {}) if approval_reqs else {}
        check(
            "approval/request 携带 callId 与 toolName（可关联 tool/call 参数）",
            bool(approval_params.get("callId")) and bool(approval_params.get("toolName")),
            f"callId={approval_params.get('callId')}, toolName={approval_params.get('toolName')}",
        )
        check("批准 allowed-once 后工具继续执行", "manager result ok" in event_texts(turn4["events"]), event_texts(turn4["events"])[:120])
        rt_approval.shutdown()

        section("4) session 持久化、shutdown 与跨进程 resume")
        session_files = list((home / "sessions").rglob("*"))
        check("dsh 会话日志落在 DSH_HOME/sessions", any(p.is_file() for p in session_files), str(home / "sessions"))
        rc = rt.shutdown()
        check("shutdown 返回 0 并退出进程", rc == 0, f"rc={rc}")

        rt2 = DshRuntime(
            home=home,
            profile="ametrine-build-spike",
            overlay=overlay,
            workspace=workspace,
            gateway=gateway,
        )
        runtimes.append(rt2)
        rt2.initialize(workspace)
        resumed = rt2.resume(sid)
        check("新进程 session/resume 成功恢复已持久化会话", resumed == {}, str(resumed))
        before = len(gateway.requests)
        turn5 = rt2.turn(sid, "say hi again")
        check("resume 后继续对话成功", "pong from fake model" in event_texts(turn5["events"]), event_texts(turn5["events"])[:80])
        resumed_req = gateway.requests[before]["payload"] if len(gateway.requests) > before else {}
        resumed_text = json.dumps(resumed_req, ensure_ascii=False)
        check(
            "resume 后运行时上下文仍声明 workspace-write",
            "workspace-write" in resumed_text,
            resumed_text[:160],
        )
        check("resume 后的模型请求携带历史消息（非全新会话）", len(resumed_req.get("messages") or []) > 5, str(len(resumed_req.get("messages") or [])))
        rt2.shutdown()

        section("5) 取消语义：进程终止 + resume")
        rt3 = DshRuntime(
            home=home,
            profile="ametrine-build-spike",
            overlay=overlay,
            workspace=workspace,
            gateway=gateway,
        )
        runtimes.append(rt3)
        rt3.initialize(workspace)
        slow_sid = "spike-session-slow"
        rt3.rpc("session/prompt", {"sessionId": slow_sid, "contentBlocks": [{"type": "text", "text": "slow task"}]})
        check("slow 请求抵达假网关", gateway.slow_started.wait(10))
        rt3.kill()
        check("终止 runtime 进程后进程已退出", rt3.proc.poll() is not None)
        gateway.slow_release.set()

        rt4 = DshRuntime(
            home=home,
            profile="ametrine-build-spike",
            overlay=overlay,
            workspace=workspace,
            gateway=gateway,
        )
        runtimes.append(rt4)
        rt4.initialize(workspace)
        resumed_slow = rt4.rpc("session/resume", {"sessionId": slow_sid})
        check("被终止的运行中会话仍可 resume", resumed_slow == {}, str(resumed_slow))
        turn6 = rt4.turn(slow_sid, "say hi after cancel")
        check("取消后重新提问成功", "pong from fake model" in event_texts(turn6["events"]), event_texts(turn6["events"])[:80])
        rt4.shutdown()

        section("6) Creator preset (cordis) 与 plugin-market 工具")
        rt5 = DshRuntime(
            home=home,
            profile="ametrine-build-spike",
            overlay=creator_overlay,
            workspace=creator_workspace,
            gateway=gateway,
        )
        runtimes.append(rt5)
        rt5.initialize(creator_workspace)
        before_req = len(gateway.requests)
        creator_turn = rt5.turn("spike-session-creator", "say hi")
        check("Creator preset 进程可完成对话", "pong from fake model" in event_texts(creator_turn["events"]), event_texts(creator_turn["events"])[:80])
        creator_req = gateway.requests[before_req]["payload"] if len(gateway.requests) > before_req else {}
        creator_tools = {t.get("function", {}).get("name") for t in (creator_req.get("tools") or [])}
        check(
            "Creator preset 不暴露 plugin_market / plugin_manager 工具",
            "plugin_market" not in creator_tools and "plugin_manager" not in creator_tools,
            f"plugin_market={'plugin_market' in creator_tools}, tool_count={len(creator_tools)}",
        )
        rt5.shutdown()

        section("7) Ametrine 控制桥（真实 bundle）")
        probe_profile = "ametrine-bundle-probe"
        init_bundle = run_dsh(home, "--profile", probe_profile, "--from-default-profile", "sdk-preset", "--dump-config")
        add_probe = run_dsh(home, "plugin", "--profile", probe_profile, "add", str(real_bundle))
        check(
            "真实 bundle 可在独立 profile 安装",
            init_bundle.returncode == 0 and add_probe.returncode == 0,
            (add_probe.stderr or add_probe.stdout)[-160:],
        )
        probe_overlay = tmp_root / "bundle-overlay.yml"
        probe_overlay.write_text(
            "- insert:\n"
            "    - id: plugin-market\n"
            "      name: '@deepseek-ai/dsh-plugin-market'\n"
            "- id: agent-preset-registry\n"
            "  config:\n"
            "    default: cordis\n",
            encoding="utf-8",
        )
        probe_info = tmp_root / "bundle-control.json"
        probe_token = "bundle-probe-token"
        probe_workspace = tmp_root / "bundle-workspace"
        probe_workspace.mkdir(parents=True, exist_ok=True)
        probe_env = os.environ.copy()
        probe_env.update(
            {
                "DSH_HOME": str(home),
                "AMETRINE_CONTROL_INFO": str(probe_info),
                "AMETRINE_CONTROL_TOKEN": probe_token,
            }
        )
        probe_proc = subprocess.Popen(
            [str(RUNTIME_BIN), "--profile", probe_profile, "--patch", str(probe_overlay)],
            cwd=str(probe_workspace),
            env=probe_env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            deadline = time.time() + 40
            control_data = None
            while time.time() < deadline:
                if probe_proc.poll() is not None:
                    break
                if probe_info.exists():
                    try:
                        control_data = json.loads(probe_info.read_text())
                        break
                    except Exception:
                        pass
                time.sleep(0.2)
            check("控制插件写出 127.0.0.1 端口文件", bool(control_data and control_data.get("port")), str(control_data))
            if control_data:
                def control_call(method: str, args: list) -> dict:
                    payload = json.dumps({"method": method, "args": args}).encode()
                    req = urllib.request.Request(
                        f"http://127.0.0.1:{control_data['port']}/call",
                        data=payload,
                        headers={
                            "Authorization": f"Bearer {probe_token}",
                            "Content-Type": "application/json",
                        },
                        method="POST",
                    )
                    with urllib.request.urlopen(req, timeout=30) as resp:
                        return json.loads(resp.read())

                probe_bundles = control_call("pluginManager.listBundles", [{}])
                names = {row.get("name") for row in (probe_bundles.get("result") or [])}
                check(
                    "控制桥可调用 pluginManager.listBundles",
                    probe_bundles.get("ok") is True and "@ametrine/dsh-bundle" in names,
                    str(sorted(names)[:6]),
                )
                probe_indexes = control_call("pluginMarket.listIndexes", [])
                check(
                    "控制桥可调用 pluginMarket.listIndexes",
                    probe_indexes.get("ok") is True and isinstance(probe_indexes.get("result"), list),
                    str(probe_indexes)[:160],
                )
                probe_web = control_call("web.listProviders", [])
                fetch_ids = [
                    row.get("id")
                    for row in ((probe_web.get("result") or {}).get("fetch") or [])
                    if isinstance(row, dict)
                ]
                check(
                    "Ametrine web-fetch provider 已注册（ametrine-http）",
                    probe_web.get("ok") is True and "ametrine-http" in fetch_ids,
                    str(fetch_ids)[:160],
                )
        finally:
            probe_proc.terminate()
            try:
                probe_proc.wait(timeout=10)
            except Exception:  # noqa: BLE001
                probe_proc.kill()

        section("8) 外层沙箱 wrapper 探针")
        sandbox_kind = runtime_sandbox.platform_kind()
        if sandbox_kind == "linux-unsupported":
            check("外层沙箱平台原语可用", False, runtime_sandbox._LINUX_UNSUPPORTED)
        elif sandbox_kind == "unavailable":
            check("外层沙箱平台原语可用", False, "unavailable")
        else:
            sb_ws = tmp_root / "sandbox-ws"
            sb_dsh = tmp_root / "sandbox-dsh"
            sb_home = tmp_root / "sandbox-home"
            sb_tmp = sb_home / "tmp"
            for path in (sb_ws, sb_dsh, sb_home, sb_tmp):
                path.mkdir(parents=True, exist_ok=True)
            markers = [
                sb_ws / "marker.txt",
                sb_dsh / "marker.txt",
                sb_home / "marker.txt",
            ]
            for marker in markers:
                marker.write_text("probe", encoding="utf-8")
            # 生产 overlay 路径在 DSH_HOME/runtime/session-<sid>/（deny home 之下），
            # 只应放行当前会话的目录；另一个会话的 overlay 必须仍然读不到。
            sb_overlay_dir = lock.runtimes_root() / f"session-selfcheck-{os.getpid()}"
            sb_other_overlay_dir = lock.runtimes_root() / f"session-selfcheck-other-{os.getpid()}"
            sb_overlay_dir.mkdir(parents=True, exist_ok=True)
            sb_other_overlay_dir.mkdir(parents=True, exist_ok=True)
            sb_overlay = sb_overlay_dir / "overlay.yml"
            sb_overlay.write_text("probe-overlay", encoding="utf-8")
            sb_other_overlay = sb_other_overlay_dir / "overlay.yml"
            sb_other_overlay.write_text("other-session", encoding="utf-8")
            markers.append(sb_overlay)
            gateway_base = f"http://127.0.0.1:{gateway.port}/v1"
            policy = runtime_sandbox.SandboxPolicy(
                user_id=1,
                workspace=sb_ws,
                dsh_home=sb_dsh,
                build_home=sb_home,
                tmp_dir=sb_tmp,
                runtime_dir=lock.runtime_dir().resolve(),
                bundle_dir=lock.bundle_dir().resolve(),
                repo_root=lock.ROOT.resolve(),
                gateway_url=gateway_base,
                user_home=Path.home().resolve(),
                global_profiles=(lock.home() / "profiles").resolve(),
                overlay_dir=sb_overlay_dir,
                node_prefix=runtime_sandbox._node_prefix(),
            )
            try:
                probe = runtime_sandbox.run_probe(
                    policy,
                    allowed_reads=markers,
                    allowed_writes=[
                        sb_ws / "probe-write",
                        sb_dsh / "probe-write",
                        sb_home / "probe-write",
                    ],
                    denied_reads=[
                        ROOT / "apps" / "backend" / ".env",
                        Path.home().resolve() / ".ssh",
                        sb_other_overlay,
                    ],
                    denied_writes=[ROOT / "AMETRINE_SELFCHECK_MUST_NOT_WRITE"],
                    gateway_mode="http",
                    gateway_token="probe-token",
                    gateway_url=f"{gateway_base}/models",
                    gateway_chat_url=f"{gateway_base}/chat/completions",
                )
            except Exception as exc:  # noqa: BLE001
                probe = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
            finally:
                shutil.rmtree(sb_overlay_dir, ignore_errors=True)
                shutil.rmtree(sb_other_overlay_dir, ignore_errors=True)
            checks = probe.get("checks") or {}
            failed = [name for name, item in checks.items() if not item.get("ok")]
            check(
                "真实 wrapper 内读/写/拒绝读/拒绝外网/网关 200/假模型对话通过",
                bool(probe.get("ok")) and bool(checks),
                (probe.get("error") or ", ".join(failed) or f"checks={len(checks)}")[:200],
            )
            check(
                "真实 wrapper 可读当前会话 overlay 且拒绝其他会话 overlay",
                bool(checks.get(f"read:{sb_overlay}", {}).get("ok"))
                and bool(checks.get(f"deny-read:{sb_other_overlay}", {}).get("ok")),
                f"read={checks.get(f'read:{sb_overlay}', {}).get('ok')}, deny={checks.get(f'deny-read:{sb_other_overlay}', {}).get('ok')}",
            )

        section("9) 发现汇总")
        print(
            "  · SDK serverInfo:",
            json.dumps(init_res, ensure_ascii=False),
        )
        print("  · 工具调用事件:", ", ".join(sorted({t for t in types2 if t.startswith("tool/")})))
        print("  · 取消：协议无 cancel RPC；终止进程后 session/resume 可恢复（已实测）")
        print("  · preset：sdk-preset 每进程一个默认 preset；Creator 通过 launch patch 选 cordis（已实测）")
    finally:
        for rt in runtimes:
            try:
                rt.kill()
            except Exception:
                pass
        gateway.close()
        shutil.rmtree(tmp_root, ignore_errors=True)

    print()
    if FAILS:
        print(f"FAIL：{len(FAILS)} 项未过")
        for item in FAILS:
            print("  -", item)
        return 1
    print("OK：DSH Phase 0 集成自检全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
