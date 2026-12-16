#!/usr/bin/env python3
"""launchd 生产服务运行器：无 reload 单 worker uvicorn + 自带轮转日志。

launchd 不管日志轮转；这里让 uvicorn 作为子进程运行，由本进程持续读取它的
stdout/stderr 并写入按大小轮转的 `backend.log`（默认 10MB × 5 份）。收到
SIGTERM/SIGINT 时把信号转发给 uvicorn 做优雅关停（lifespan 收尾、关 dsh/DB），
超时再 SIGKILL。子进程退出后本进程以同一退出码退出，launchd 的 KeepAlive 负责拉起。
"""

from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "apps" / "backend"
DEFAULT_LOG_FILE = Path.home() / "Library" / "Logs" / "Ametrine" / "backend.log"
DEFAULT_MAX_BYTES = 10 * 1024 * 1024
DEFAULT_BACKUPS = 5
DEFAULT_GRACE_SECONDS = 20


class RotatingLogWriter:
    """线程安全的按大小轮转文件写入（0600，目录 0700）。"""

    def __init__(self, path: Path | str, max_bytes: int = DEFAULT_MAX_BYTES, backups: int = DEFAULT_BACKUPS):
        self.path = Path(os.path.expanduser(str(path)))
        self.max_bytes = max(1, int(max_bytes))
        self.backups = max(0, int(backups))
        self._lock = threading.Lock()
        self._file = None
        self._size = 0

    def open(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            self.path.parent.chmod(0o700)
        except OSError:
            pass
        self._open_append()

    def _open_append(self) -> None:
        fd = os.open(str(self.path), os.O_CREAT | os.O_WRONLY | os.O_APPEND, 0o600)
        try:
            os.chmod(str(self.path), 0o600)
        except OSError:
            pass
        self._file = os.fdopen(fd, "ab", buffering=0)
        self._size = os.fstat(fd).st_size

    def close(self) -> None:
        with self._lock:
            if self._file is not None:
                try:
                    self._file.close()
                except OSError:
                    pass
                self._file = None

    def _rotate(self) -> None:
        if self._file is not None:
            try:
                self._file.close()
            except OSError:
                pass
            self._file = None
        if self.backups <= 0:
            try:
                self.path.unlink()
            except FileNotFoundError:
                pass
        else:
            oldest = self.path.with_name(f"{self.path.name}.{self.backups}")
            try:
                oldest.unlink()
            except FileNotFoundError:
                pass
            for idx in range(self.backups - 1, 0, -1):
                src = self.path.with_name(f"{self.path.name}.{idx}")
                dst = self.path.with_name(f"{self.path.name}.{idx + 1}")
                try:
                    os.replace(src, dst)
                except FileNotFoundError:
                    pass
            try:
                os.replace(self.path, self.path.with_name(f"{self.path.name}.1"))
            except FileNotFoundError:
                pass
        self._open_append()

    def write(self, data: bytes | str) -> None:
        if isinstance(data, str):
            data = data.encode("utf-8", "replace")
        if not data:
            return
        with self._lock:
            if self._file is None:
                self._open_append()
            if self._size > 0 and self._size + len(data) > self.max_bytes:
                self._rotate()
            self._file.write(data)
            self._size += len(data)


def build_uvicorn_command(host: str, port: int, grace_seconds: int = DEFAULT_GRACE_SECONDS) -> list[str]:
    """生产 uvicorn 命令：明确不带 --reload，也不带 --workers（单 worker guard 在应用内）。"""
    return [
        sys.executable,
        "-m",
        "uvicorn",
        "main:app",
        "--host",
        str(host),
        "--port",
        str(port),
        "--timeout-graceful-shutdown",
        str(int(grace_seconds)),
    ]


def production_env(host: str, port: int) -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    env["AMETRINE_ENV"] = "production"
    env["AMETRINE_SERVE_FRONTEND"] = "1"
    env.setdefault("AMETRINE_FRONTEND_DIST", str(ROOT / "apps" / "frontend" / "dist"))
    env["AMETRINE_BUILD_GATEWAY_BASE"] = f"http://{host}:{port}/api/build/gateway/v1"
    return env


def _pipe_to_writer(pipe, writer: RotatingLogWriter) -> None:
    try:
        while True:
            chunk = pipe.readline()
            if not chunk:
                break
            writer.write(chunk)
    finally:
        try:
            pipe.close()
        except OSError:
            pass


def run_server(host: str, port: int, log_file: Path | str, *, max_bytes: int, backups: int, grace_seconds: int) -> int:
    writer = RotatingLogWriter(log_file, max_bytes=max_bytes, backups=backups)
    writer.open()
    writer.write(
        f"===== Ametrine production service start {time.strftime('%Y-%m-%d %H:%M:%S')} "
        f"host={host} port={port} =====\n"
    )
    cmd = build_uvicorn_command(host, port, grace_seconds)
    env = production_env(host, port)
    child = subprocess.Popen(
        cmd,
        cwd=str(BACKEND),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    reader = threading.Thread(target=_pipe_to_writer, args=(child.stdout, writer), daemon=True)
    reader.start()
    stop = {"requested": False, "forwarded": False}

    def handle_signal(signum, _frame):
        stop["requested"] = True
        if not stop["forwarded"] and child.poll() is None:
            stop["forwarded"] = True
            try:
                child.send_signal(signal.SIGTERM)
            except ProcessLookupError:
                pass

    old_term = signal.signal(signal.SIGTERM, handle_signal)
    old_int = signal.signal(signal.SIGINT, handle_signal)
    deadline: float | None = None
    try:
        while child.poll() is None:
            if stop["requested"] and deadline is None:
                deadline = time.monotonic() + max(1, int(grace_seconds))
            if deadline is not None and time.monotonic() > deadline:
                try:
                    child.kill()
                except ProcessLookupError:
                    pass
                deadline = None
            time.sleep(0.2)
    finally:
        signal.signal(signal.SIGTERM, old_term)
        signal.signal(signal.SIGINT, old_int)
        reader.join(timeout=2)
        code = child.wait()
        writer.write(
            f"===== Ametrine production service exit code={code} "
            f"{time.strftime('%Y-%m-%d %H:%M:%S')} =====\n"
        )
        writer.close()
    return int(code if code is not None else 1)


def main() -> int:
    parser = argparse.ArgumentParser(description="Ametrine launchd 生产运行器")
    parser.add_argument("--host", default=os.environ.get("AMETRINE_BACKEND_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("AMETRINE_BACKEND_PORT", "3000")))
    parser.add_argument("--log-file", default=os.environ.get("AMETRINE_PROD_LOG", str(DEFAULT_LOG_FILE)))
    parser.add_argument("--max-bytes", type=int, default=int(os.environ.get("AMETRINE_LOG_MAX_BYTES", str(DEFAULT_MAX_BYTES))))
    parser.add_argument("--backups", type=int, default=int(os.environ.get("AMETRINE_LOG_BACKUPS", str(DEFAULT_BACKUPS))))
    parser.add_argument("--grace-seconds", type=int, default=DEFAULT_GRACE_SECONDS)
    args = parser.parse_args()
    return run_server(
        args.host,
        args.port,
        args.log_file,
        max_bytes=args.max_bytes,
        backups=args.backups,
        grace_seconds=args.grace_seconds,
    )


if __name__ == "__main__":
    raise SystemExit(main())
