"""外层 OS 沙箱：在 dsh runtime 之外再套一层读/写/网络边界。

dsh 自带的 workspace-write 只限制写（bash/filesystem 的写路径），不限制 agent
读取宿主敏感文件，也不限制它直连公网。这里不改 dsh 源码，而是在 spawn 之前
用平台原语包裹整个 runtime 进程：

- macOS：`sandbox-exec`（Seatbelt），deny default + 读/写/网络白名单；
- Linux：`bwrap`（bubblewrap），只挂载必要的只读系统目录与用户运行目录。

策略口径：
- 允许读：运行时目录、node 前缀、bundle、全局 profiles、当前用户 workspace、
  当前用户 DSH_HOME、当前用户 build HOME、系统目录；
- 拒绝读：用户主目录其余内容（`.ssh`、仓库 `.env`/日志、其他用户 workspace
  与 DSH_HOME 都在里面）；
- 允许写：当前 workspace、当前用户 DSH_HOME、当前用户 build HOME（含 TMPDIR）；
- 网络：macOS 仅允许 loopback 上配置的网关端口；Linux bwrap 使用独立 netns
  （无法连宿主 loopback，启动探针会因此 fail-closed，需要后续 relay 才能启用）。

启动时 `verify_startup()` 在真实 wrapper 内跑一遍探针；任何一项不过就拒绝启动
Build，绝不退回无隔离执行。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from . import lock


@dataclass(frozen=True)
class SandboxPolicy:
    user_id: int
    workspace: Path
    dsh_home: Path
    build_home: Path
    tmp_dir: Path
    runtime_dir: Path
    bundle_dir: Path
    repo_root: Path
    gateway_url: str
    user_home: Path
    global_profiles: Path
    node_prefix: Path | None = None

    def __post_init__(self) -> None:
        for name in (
            "workspace",
            "dsh_home",
            "build_home",
            "tmp_dir",
            "runtime_dir",
            "bundle_dir",
            "repo_root",
            "user_home",
            "global_profiles",
        ):
            object.__setattr__(self, name, Path(getattr(self, name)).resolve())
        if self.node_prefix is not None:
            object.__setattr__(self, "node_prefix", Path(self.node_prefix).resolve())

    @classmethod
    def for_user(cls, user_id: int, workspace: Path, dsh_home: Path) -> "SandboxPolicy":
        return cls(
            user_id=user_id,
            workspace=Path(workspace).expanduser().resolve(),
            dsh_home=Path(dsh_home).expanduser().resolve(),
            build_home=lock.user_build_home(user_id).resolve(),
            tmp_dir=lock.user_tmp(user_id).resolve(),
            runtime_dir=lock.runtime_dir().resolve(),
            bundle_dir=lock.bundle_dir().resolve(),
            repo_root=lock.ROOT.resolve(),
            gateway_url=lock.gateway_base(),
            user_home=Path.home().resolve(),
            global_profiles=(lock.home() / "profiles").resolve(),
            node_prefix=_node_prefix(),
        )


def _node_prefix() -> Path | None:
    node = shutil.which("node")
    if not node:
        return None
    resolved = Path(node).resolve()
    # ~/.nvm/versions/node/v24.22.0/bin/node -> prefix 是版本根目录
    return resolved.parent.parent


def platform_kind() -> str:
    if sys.platform == "darwin":
        return "seatbelt" if Path("/usr/bin/sandbox-exec").exists() else "unavailable"
    if sys.platform.startswith("linux"):
        return "bwrap" if shutil.which("bwrap") else "unavailable"
    return "unavailable"


def _quote(value: Path | str) -> str:
    return str(value).replace("\\", "\\\\").replace('"', '\\"')


def _ancestors(path: Path) -> list[Path]:
    out: list[Path] = []
    for parent in path.parents:
        out.append(parent)
    return out


def _gateway_port(gateway_url: str) -> int:
    parsed = urlparse(gateway_url)
    return parsed.port or (443 if parsed.scheme == "https" else 80)


def seatbelt_profile(policy: SandboxPolicy) -> str:
    home = policy.user_home
    port = _gateway_port(policy.gateway_url)

    read_allow = [
        policy.runtime_dir,
        policy.workspace,
        policy.dsh_home,
        policy.build_home,
        policy.bundle_dir,
        policy.global_profiles,
    ]
    if policy.node_prefix is not None:
        read_allow.append(policy.node_prefix)

    write_allow = [policy.workspace, policy.dsh_home, policy.build_home]

    # 路径解析需要 stat 祖先目录；只放 metadata，不放 read-data/list。
    metadata_literals: set[Path] = set()
    for path in [home, *read_allow, *write_allow]:
        metadata_literals.update(_ancestors(path))
        metadata_literals.add(path)

    lines = [
        "(version 1)",
        "(deny default)",
        "(allow process*)",
        "(allow sysctl-read)",
        "(allow mach-lookup)",
        "(allow ipc-posix-shm)",
        "(allow file-read*)",
        f'(deny file-read* (subpath "{_quote(home)}"))',
        f'(deny file-read* (subpath "{_quote(policy.repo_root)}"))',
        "(allow file-read* "
        + " ".join(f'(subpath "{_quote(path)}")' for path in read_allow)
        + ")",
        "(allow file-read-metadata "
        + " ".join(f'(literal "{_quote(path)}")' for path in sorted(metadata_literals))
        + ")",
        "(deny file-write*)",
        "(allow file-write* "
        + " ".join(f'(subpath "{_quote(path)}")' for path in write_allow)
        + ' (literal "/dev/null") (literal "/dev/tty"))',
        # Seatbelt 的 remote ip 只接受 `localhost` 或 `*` 作为 host，不接受数字 IP。
        f'(allow network-outbound (remote ip "localhost:{port}"))',
    ]
    return "\n".join(lines) + "\n"


def _bwrap_command(command: list[str], policy: SandboxPolicy) -> list[str]:
    bwrap = shutil.which("bwrap")
    if not bwrap:
        raise RuntimeError("Linux 沙箱需要 bubblewrap（bwrap），当前系统未安装；拒绝启动 Build")
    args = [
        bwrap,
        "--unshare-all",
        "--die-with-parent",
        "--new-session",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
    ]
    for system_dir in ("/usr", "/bin", "/sbin", "/lib", "/lib64", "/etc", "/opt"):
        if Path(system_dir).exists():
            args += ["--ro-bind", system_dir, system_dir]
    for path in (
        policy.runtime_dir,
        policy.bundle_dir,
        policy.global_profiles,
    ):
        if path.exists():
            args += ["--ro-bind", str(path), str(path)]
    if policy.node_prefix is not None and policy.node_prefix.exists():
        args += ["--ro-bind", str(policy.node_prefix), str(policy.node_prefix)]
    for path in (policy.workspace, policy.dsh_home, policy.build_home):
        path.mkdir(parents=True, exist_ok=True)
        args += ["--bind", str(path), str(path)]
    args += ["--chdir", str(policy.workspace), "--", *command]
    return args


def wrap_command(command: list[str], policy: SandboxPolicy) -> list[str]:
    kind = platform_kind()
    if kind == "seatbelt":
        profile = seatbelt_profile(policy)
        return ["/usr/bin/sandbox-exec", "-p", profile, *command]
    if kind == "bwrap":
        return _bwrap_command(command, policy)
    raise RuntimeError(
        "当前平台没有可用的外层沙箱（macOS 需要 /usr/bin/sandbox-exec，"
        "Linux 需要 bwrap）；拒绝在无隔离情况下启动 Build"
    )


_PROBE_RUNNER = r'''
import json
import os
import socket
import sys


def main():
    with open(sys.argv[1], encoding="utf-8") as fh:
        cfg = json.load(fh)
    checks = {}

    def record(name, ok, detail=""):
        checks[name] = {"ok": bool(ok), "detail": str(detail)[:300]}

    for path in cfg.get("allowed_reads", []):
        try:
            with open(path, "rb") as handle:
                handle.read(64)
            record("read:" + path, True)
        except Exception as exc:  # noqa: BLE001
            record("read:" + path, False, repr(exc))

    for path in cfg.get("allowed_writes", []):
        try:
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("probe")
            os.unlink(path)
            record("write:" + path, True)
        except Exception as exc:  # noqa: BLE001
            record("write:" + path, False, repr(exc))

    for path in cfg.get("denied_reads", []):
        if not os.path.exists(path):
            # 沙箱连祖先目录的 metadata 都拒绝，路径看起来「不存在」也是拒绝。
            record("deny-read:" + path, True, "hidden-inaccessible")
            continue
        try:
            if os.path.isdir(path):
                os.listdir(path)
            else:
                with open(path, "rb") as handle:
                    handle.read(32)
            record("deny-read:" + path, False, "READ_ALLOWED")
        except Exception as exc:  # noqa: BLE001
            record("deny-read:" + path, True, type(exc).__name__)

    for path in cfg.get("denied_writes", []):
        try:
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("probe")
            try:
                os.unlink(path)
            except Exception:  # noqa: BLE001
                pass
            record("deny-write:" + path, False, "WRITE_ALLOWED")
        except Exception as exc:  # noqa: BLE001
            record("deny-write:" + path, True, type(exc).__name__)

    host = cfg.get("external_host", "1.1.1.1")
    port = int(cfg.get("external_port", 443))
    try:
        sock = socket.create_connection((host, port), timeout=2)
        sock.close()
        record("deny-external", False, "CONNECTED")
    except Exception as exc:  # noqa: BLE001
        record("deny-external", True, type(exc).__name__)

    mode = cfg.get("gateway_mode", "tcp")
    try:
        import urllib.request

        if mode == "http":
            req = urllib.request.Request(
                cfg["gateway_url"],
                headers={"Authorization": "Bearer " + cfg.get("gateway_token", "")},
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                code = resp.status
            record("gateway", code == 200, "http=%s" % code)
            chat_url = cfg.get("gateway_chat_url")
            if chat_url:
                data = json.dumps({"model": "probe", "messages": []}).encode()
                req = urllib.request.Request(
                    chat_url,
                    data=data,
                    headers={
                        "Authorization": "Bearer " + cfg.get("gateway_token", ""),
                        "Content-Type": "application/json",
                    },
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=5) as resp:
                    chat_code = resp.status
                record("gateway-chat", chat_code == 200, "http=%s" % chat_code)
        else:
            from urllib.parse import urlparse

            parsed = urlparse(cfg["gateway_url"])
            sock = socket.create_connection(
                (parsed.hostname or "127.0.0.1", parsed.port or 80), timeout=5
            )
            sock.close()
            record("gateway", True, "tcp")
    except Exception as exc:  # noqa: BLE001
        record("gateway", False, repr(exc))

    ok = all(item["ok"] for item in checks.values())
    print(json.dumps({"ok": ok, "checks": checks}, ensure_ascii=False))
    return 0 if ok else 1


sys.exit(main())
'''


def run_probe(
    policy: SandboxPolicy,
    *,
    allowed_reads: list[Path] | None = None,
    allowed_writes: list[Path] | None = None,
    denied_reads: list[Path] | None = None,
    denied_writes: list[Path] | None = None,
    gateway_mode: str = "tcp",
    gateway_token: str | None = None,
    gateway_url: str | None = None,
    gateway_chat_url: str | None = None,
    timeout: float = 40.0,
) -> dict:
    runner_dir = policy.build_home / ".sandbox-probe"
    runner_dir.mkdir(parents=True, exist_ok=True)
    runner = runner_dir / "runner.py"
    runner.write_text(_PROBE_RUNNER, encoding="utf-8")
    config = {
        "allowed_reads": [str(path) for path in (allowed_reads or [])],
        "allowed_writes": [str(path) for path in (allowed_writes or [])],
        "denied_reads": [str(path) for path in (denied_reads or [])],
        "denied_writes": [str(path) for path in (denied_writes or [])],
        "gateway_mode": gateway_mode,
        "gateway_url": gateway_url or policy.gateway_url,
        "gateway_chat_url": gateway_chat_url or "",
        "gateway_token": gateway_token or "",
        "external_host": "1.1.1.1",
        "external_port": 443,
    }
    config_path = runner_dir / "config.json"
    config_path.write_text(json.dumps(config), encoding="utf-8")

    python = "/usr/bin/python3"
    if not Path(python).exists():
        python = sys.executable
    argv = wrap_command([python, str(runner), str(config_path)], policy)
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(policy.build_home),
        "TMPDIR": str(policy.tmp_dir),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    policy.tmp_dir.mkdir(parents=True, exist_ok=True)
    try:
        proc = subprocess.run(
            argv,
            env=env,
            text=True,
            capture_output=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "sandbox probe timed out"}
    lines = [line for line in proc.stdout.splitlines() if line.strip()]
    if not lines:
        return {
            "ok": False,
            "error": "sandbox probe produced no output",
            "rc": proc.returncode,
            "stderr": proc.stderr[-500:],
        }
    try:
        result = json.loads(lines[-1])
    except json.JSONDecodeError:
        return {
            "ok": False,
            "error": "sandbox probe output is not JSON",
            "stdout": proc.stdout[-500:],
            "stderr": proc.stderr[-500:],
        }
    result["rc"] = proc.returncode
    return result


@contextmanager
def _probe_gateway():
    """启动一个临时回环 HTTP 服务充当网关。

    后端 warm-up 时真实网关端口可能还没 bind；这里验证的是「沙箱内能通过
    loopback HTTP 打到网关端口」，白名单端口规则与真实会话一致。
    """

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # noqa: D401
            return

        def _ok(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                self.rfile.read(length)
            body = b'{"ok":true,"data":[]}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = _ok
        do_POST = _ok

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{port}/api/build/gateway/v1"
        yield base, f"{base}/chat/completions"
    finally:
        server.shutdown()
        server.server_close()


def verify_startup() -> dict:
    """在真实沙箱里验证读/写/外网/网关，任何失败都拒绝启动 Build。"""
    kind = platform_kind()
    if kind == "unavailable":
        raise RuntimeError(
            "没有可用的外层沙箱：macOS 需要 /usr/bin/sandbox-exec，Linux 需要 bwrap；"
            "为避免 Build runtime 无隔离运行，拒绝启动"
        )

    base = lock.build_home_root() / ".sandbox-probe"
    workspace = base / "workspace"
    dsh_home = base / "dsh"
    build_home = base / "home"
    tmp_dir = build_home / "tmp"
    for path in (workspace, dsh_home, build_home, tmp_dir):
        path.mkdir(parents=True, exist_ok=True)

    workspace_marker = workspace / "marker.txt"
    dsh_marker = dsh_home / "marker.txt"
    home_marker = build_home / "marker.txt"
    for marker in (workspace_marker, dsh_marker, home_marker):
        marker.write_text("probe", encoding="utf-8")

    other_workspace = lock.workspaces_root() / "_sandbox_probe_other"
    other_workspace.mkdir(parents=True, exist_ok=True)
    other_marker = other_workspace / "secret.txt"
    other_marker.write_text("other-user", encoding="utf-8")

    with _probe_gateway() as (gateway_url, chat_url):
        policy = SandboxPolicy(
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
            node_prefix=_node_prefix(),
        )
        denied_reads = [
            other_marker,
            Path.home().resolve() / ".ssh",
            lock.ROOT / "apps" / "backend" / ".env",
            lock.ROOT / "apps" / "backend" / "ametrine.log",
        ]
        result = run_probe(
            policy,
            allowed_reads=[workspace_marker, dsh_marker, home_marker],
            allowed_writes=[
                workspace / ".probe-write",
                dsh_home / ".probe-write",
                build_home / ".probe-write",
            ],
            denied_reads=denied_reads,
            denied_writes=[lock.ROOT / "AMETRINE_SANDBOX_PROBE_MUST_NOT_WRITE"],
            gateway_mode="http",
            gateway_token="probe",
            gateway_url=gateway_url + "/models",
            gateway_chat_url=chat_url,
        )
    if not result.get("ok"):
        failed = [
            name
            for name, item in (result.get("checks") or {}).items()
            if not item.get("ok")
        ]
        detail = result.get("error") or ", ".join(failed) or "unknown"
        raise RuntimeError(f"外层沙箱启动探针失败：{detail}")
    return result
