#!/usr/bin/env python
"""真实外层沙箱探针：在 Seatbelt / bwrap 内验证读/写/网络边界。

断言：
- 能读项目根 / 显式额外只读根 / 只读资产根 / DSH_HOME / build HOME，能写项目根与运行目录；
- 额外只读根与资产根不可写；write=false 时项目根不可写但可读；
- 读 `apps/backend/.env`、`ametrine.log`、项目根内 `.env`、`~/.ssh`、其他用户 workspace、
  其他项目根与其他会话 overlay 被拒；
- 写仓库路径 / 其他用户目录 / 其他项目根被拒；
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


def _first_asset_marker(roots: list[Path]) -> tuple[Path | None, Path | None]:
    for root in roots:
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("SKILL.md")):
            if path.is_file():
                return root, path
        for path in sorted(root.rglob("*")):
            if path.is_file():
                return root, path
    return None, None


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
    workspace = lock.projects_root() / f".probe-project-{token}"
    extra_root = lock.projects_root() / f".probe-extra-{token}"
    other_project = lock.projects_root() / f".probe-other-project-{token}"
    temp_asset = base / "assets"
    dsh_home = base / "dsh"
    build_home = base / "home"
    tmp_dir = build_home / "tmp"
    other_workspace = lock.workspaces_root() / f".probe-other-ws-{token}"
    other_dsh = lock.home() / "users" / f"u999999{token[:4]}"
    gitignore_marker = other_dsh / "sessions" / "proj" / "session.jsonl"
    overlay_dir = lock.runtimes_root() / f"session-probe-{token}"
    other_overlay_dir = lock.runtimes_root() / f"session-other-{token}"
    asset_root, asset_marker = _first_asset_marker(lock.asset_roots())
    if asset_root is None or asset_marker is None:
        asset_root = temp_asset
        asset_marker = temp_asset / "SKILL.md"
    try:
        for path in (
            workspace,
            extra_root,
            other_project,
            dsh_home,
            build_home,
            tmp_dir,
            other_workspace,
            gitignore_marker.parent,
            overlay_dir,
            other_overlay_dir,
        ):
            path.mkdir(parents=True, exist_ok=True)
        if asset_root == temp_asset:
            temp_asset.mkdir(parents=True, exist_ok=True)
            asset_marker.write_text("probe-asset", encoding="utf-8")
        markers = {
            "workspace": workspace / "marker.txt",
            "dsh_home": dsh_home / "marker.txt",
            "build_home": build_home / "marker.txt",
            "extra": extra_root / "marker.txt",
        }
        for path in markers.values():
            path.write_text("probe", encoding="utf-8")
        workspace_env = workspace / ".env"
        workspace_env.write_text("SECRET=must-not-read\n", encoding="utf-8")
        other_ws_secret = other_workspace / "secret.txt"
        other_ws_secret.write_text("other-user", encoding="utf-8")
        other_project_secret = other_project / "secret.txt"
        other_project_secret.write_text("other-project", encoding="utf-8")
        gitignore_marker.write_text('{"secret":true}\n', encoding="utf-8")
        overlay_marker = overlay_dir / "overlay.yml"
        overlay_marker.write_text("probe-overlay", encoding="utf-8")
        other_overlay_marker = other_overlay_dir / "overlay.yml"
        other_overlay_marker.write_text("other-session-overlay", encoding="utf-8")

        gateway = ProbeGateway()
        proxy_server = ProbeGateway()
        denied_server = ProbeGateway()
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
                extra_read_roots=(extra_root,),
                asset_roots=(asset_root,),
                write_enabled=True,
                proxy_port=proxy_server.port,
            )
            denied_reads = [
                lock.ROOT / "apps" / "backend" / ".env",
                lock.ROOT / "apps" / "backend" / "ametrine.log",
                Path.home().resolve() / ".ssh",
                other_ws_secret,
                other_project_secret,
                workspace_env,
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
                other_project / "write.txt",
                extra_root / "write.txt",
                asset_root / "write.txt",
            ]
            result = runtime_sandbox.run_probe(
                policy,
                allowed_reads=[
                    *markers.values(),
                    asset_marker,
                    overlay_marker,
                ],
                allowed_writes=[
                    workspace / "probe-write",
                    dsh_home / "probe-write",
                    build_home / "probe-write",
                    tmp_dir / "probe-write",
                ],
                denied_reads=denied_reads,
                denied_writes=denied_writes,
                allowed_local_ports=[proxy_server.port],
                denied_local_ports=[denied_server.port],
                gateway_mode="http",
                gateway_token="probe-token",
                gateway_url=f"{gateway_base}/models",
                gateway_chat_url=f"{gateway_base}/chat/completions",
            )
            readonly_policy = runtime_sandbox.SandboxPolicy(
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
                extra_read_roots=(extra_root,),
                asset_roots=(asset_root,),
                write_enabled=False,
            )
            readonly_result = runtime_sandbox.run_probe(
                readonly_policy,
                allowed_reads=[markers["workspace"], markers["extra"], asset_marker],
                denied_writes=[workspace / "readonly-write"],
                gateway_mode="tcp",
            )
        finally:
            gateway.close()
            proxy_server.close()
            denied_server.close()
    finally:
        shutil.rmtree(base, ignore_errors=True)
        shutil.rmtree(workspace, ignore_errors=True)
        shutil.rmtree(extra_root, ignore_errors=True)
        shutil.rmtree(other_project, ignore_errors=True)
        shutil.rmtree(other_workspace, ignore_errors=True)
        shutil.rmtree(other_dsh, ignore_errors=True)
        shutil.rmtree(overlay_dir, ignore_errors=True)
        shutil.rmtree(other_overlay_dir, ignore_errors=True)

    failed = 0
    for label, outcome in (("capabilities", result), ("readonly", readonly_result)):
        checks = outcome.get("checks") or {}
        if not checks:
            print(f"✗ {label} 探针没有检查结果：{outcome.get('error')} {outcome.get('stderr', '')}")
            return 1
        for name, item in checks.items():
            ok = bool(item.get("ok"))
            if not ok:
                failed += 1
            mark = "✓" if ok else "✗"
            detail = item.get("detail") or ""
            print(f"  {mark} [{label}] {name}" + (f"  [{detail}]" if detail else ""))

    checks = result.get("checks") or {}
    required = [
        any(k.startswith("read:") and v["ok"] for k, v in checks.items()),
        any(k.startswith("deny-read:") and v["ok"] for k, v in checks.items()),
        any(k.startswith("deny-write:") and v["ok"] for k, v in checks.items()),
        any(k.startswith("deny-external") and v["ok"] for k, v in checks.items()),
        any(k == "gateway" and v["ok"] for k, v in checks.items()),
        any(k == "gateway-chat" and v["ok"] for k, v in checks.items()),
        any(k == f"deny-read:{workspace_env}" and v["ok"] for k, v in checks.items()),
        any(
            k == f"deny-write:{extra_root / 'write.txt'}" and v["ok"]
            for k, v in checks.items()
        ),
        any(
            k == f"allow-port:{proxy_server.port}" and v["ok"]
            for k, v in checks.items()
        ),
        any(
            k == f"deny-port:{denied_server.port}" and v["ok"]
            for k, v in checks.items()
        ),
    ]
    readonly_checks = readonly_result.get("checks") or {}
    required.append(
        any(
            k == f"deny-write:{workspace / 'readonly-write'}" and v["ok"]
            for k, v in readonly_checks.items()
        )
    )
    if failed or not all(required):
        print(f"FAIL：{failed or 'category'} 项未通过")
        return 1
    print("OK：外层沙箱探针全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
