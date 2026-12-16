#!/usr/bin/env python
"""真实外层沙箱探针：在 Seatbelt / bwrap 内验证读/写/网络边界。

断言：
- 能读自己的 workspace / DSH_HOME / build HOME，能写这三处；
- 读 `apps/backend/.env`、`ametrine.log`、`~/.ssh`、其他用户 workspace 与
  DSH_HOME 被拒；
- 写仓库路径 / 其他用户目录被拒；
- 公网 TCP 被拒；
- 回环网关 `GET /models` 200 与假模型 `POST /chat/completions` 200。

用法：
    apps/backend/.venv/bin/python scripts/probe_build_sandbox.py
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "apps" / "backend"))

from src.build import lock, runtime_sandbox  # noqa: E402


class ProbeGateway:
    def __init__(self) -> None:
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                return

            def _ok(self):
                length = int(self.headers.get("Content-Length") or 0)
                if length:
                    self.rfile.read(length)
                body = json.dumps(
                    {
                        "object": "list",
                        "data": [{"id": "ametrine-build", "object": "model"}],
                    }
                ).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_GET = _ok
            do_POST = _ok

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def main() -> int:
    kind = runtime_sandbox.platform_kind()
    print(f"platform sandbox: {kind}")
    if kind == "linux-unsupported":
        print(f"✗ {runtime_sandbox._LINUX_UNSUPPORTED}")
        return 1
    if kind == "unavailable":
        print("✗ 当前平台没有可用的外层沙箱")
        return 1

    token = uuid.uuid4().hex[:8]
    base = lock.build_home_root() / f".probe-script-{token}"
    workspace = base / "workspace"
    dsh_home = base / "dsh"
    build_home = base / "home"
    tmp_dir = build_home / "tmp"
    other_workspace = lock.workspaces_root() / f".probe-other-ws-{token}"
    other_dsh = lock.home() / "users" / f"u999999{token[:4]}"
    gitignore_marker = other_dsh / "sessions" / "proj" / "session.jsonl"
    # 生产 overlay 落在 DSH_HOME/runtime/session-<sid>/overlay.yml；它在 deny home 之下，
    # 必须被当前会话目录的白名单放行，否则真实 wrapper 下 dsh --patch 会 EPERM。
    overlay_dir = lock.runtimes_root() / f"session-probe-{token}"
    other_overlay_dir = lock.runtimes_root() / f"session-other-{token}"
    try:
        for path in (
            workspace,
            dsh_home,
            build_home,
            tmp_dir,
            other_workspace,
            gitignore_marker.parent,
            overlay_dir,
            other_overlay_dir,
        ):
            path.mkdir(parents=True, exist_ok=True)
        markers = {
            "workspace": workspace / "marker.txt",
            "dsh_home": dsh_home / "marker.txt",
            "build_home": build_home / "marker.txt",
        }
        for path in markers.values():
            path.write_text("probe", encoding="utf-8")
        other_ws_secret = other_workspace / "secret.txt"
        other_ws_secret.write_text("other-user", encoding="utf-8")
        gitignore_marker.write_text('{"secret":true}\n', encoding="utf-8")
        overlay_marker = overlay_dir / "overlay.yml"
        overlay_marker.write_text("probe-overlay", encoding="utf-8")
        other_overlay_marker = other_overlay_dir / "overlay.yml"
        other_overlay_marker.write_text("other-session-overlay", encoding="utf-8")

        gateway = ProbeGateway()
        try:
            gateway_base = f"http://127.0.0.1:{gateway.port}/api/build/gateway/v1"
            policy = runtime_sandbox.SandboxPolicy(
                user_id=1,
                workspace=workspace,
                dsh_home=dsh_home,
                build_home=build_home,
                tmp_dir=tmp_dir,
                runtime_dir=lock.runtime_dir().resolve(),
                bundle_dir=lock.bundle_dir().resolve(),
                repo_root=lock.ROOT.resolve(),
                gateway_url=gateway_base,
                user_home=Path.home().resolve(),
                global_profiles=(lock.home() / "profiles").resolve(),
                overlay_dir=overlay_dir,
                node_prefix=runtime_sandbox._node_prefix(),
            )
            denied_reads = [
                lock.ROOT / "apps" / "backend" / ".env",
                lock.ROOT / "apps" / "backend" / "ametrine.log",
                Path.home().resolve() / ".ssh",
                other_ws_secret,
                gitignore_marker,
                other_overlay_marker,
            ]
            missing_on_host = [str(path) for path in denied_reads if not path.exists()]
            if missing_on_host:
                print("✗ 探针目标在宿主上不存在，无法证明拒绝：" + ", ".join(missing_on_host))
                return 1
            denied_writes = [
                lock.ROOT / f"AMETRINE_PROBE_MUST_NOT_WRITE_{token}",
                other_workspace / "write.txt",
                other_dsh / "write.txt",
            ]
            result = runtime_sandbox.run_probe(
                policy,
                allowed_reads=[*markers.values(), overlay_marker],
                allowed_writes=[
                    workspace / "probe-write",
                    dsh_home / "probe-write",
                    build_home / "probe-write",
                    tmp_dir / "probe-write",
                ],
                denied_reads=denied_reads,
                denied_writes=denied_writes,
                gateway_mode="http",
                gateway_token="probe-token",
                gateway_url=f"{gateway_base}/models",
                gateway_chat_url=f"{gateway_base}/chat/completions",
            )
        finally:
            gateway.close()
    finally:
        shutil.rmtree(base, ignore_errors=True)
        shutil.rmtree(other_workspace, ignore_errors=True)
        shutil.rmtree(other_dsh, ignore_errors=True)
        shutil.rmtree(overlay_dir, ignore_errors=True)
        shutil.rmtree(other_overlay_dir, ignore_errors=True)

    checks = result.get("checks") or {}
    if not checks:
        print(f"✗ 探针没有检查结果：{result.get('error')} {result.get('stderr', '')}")
        return 1
    failed = 0
    for name, item in checks.items():
        ok = bool(item.get("ok"))
        if not ok:
            failed += 1
        mark = "✓" if ok else "✗"
        detail = item.get("detail") or ""
        print(f"  {mark} {name}" + (f"  [{detail}]" if detail else ""))
    # 明确列出验收要求的类别
    required = [
        any(k.startswith("deny-read:") and v["ok"] for k, v in checks.items()),
        any(k.startswith("deny-external") and v["ok"] for k, v in checks.items()),
        any(k == "gateway" and v["ok"] for k, v in checks.items()),
        any(k == "gateway-chat" and v["ok"] for k, v in checks.items()),
    ]
    if failed or not all(required):
        print(f"FAIL：{failed or 'category'} 项未通过")
        return 1
    print("OK：外层沙箱探针全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
