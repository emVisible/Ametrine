"""本机生产运行模式：单 worker 锁与托管前端构建产物。

开发仍用 `dev.sh`（vite :8000 + uvicorn --reload + 不用这里）。生产由 launchd 启动
`scripts/production_runner.py`，设置 `AMETRINE_ENV=production` /
`AMETRINE_SERVE_FRONTEND=1` 后：后端不带头 reload、只允许单 worker，并由同一个
FastAPI 进程托管 `apps/frontend/dist` 的静态文件与 SPA 回退。
"""

from __future__ import annotations

import errno
import fcntl
import os
from pathlib import Path
from typing import Optional

from fastapi import HTTPException
from fastapi.responses import FileResponse, RedirectResponse

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_FRONTEND_DIST = REPO_ROOT / "apps" / "frontend" / "dist"


class SingleWorkerError(RuntimeError):
    """另一个后端进程已经持有单 worker 锁。"""


def _env_true(name: str) -> bool:
    return (os.environ.get(name) or "").strip().lower() in ("1", "true", "yes", "on")


def production_mode() -> bool:
    return (os.environ.get("AMETRINE_ENV") or "").strip().lower() == "production" or _env_true(
        "AMETRINE_SERVE_FRONTEND"
    )


def frontend_dist_dir() -> Path:
    raw = (os.environ.get("AMETRINE_FRONTEND_DIST") or "").strip()
    return Path(os.path.expanduser(raw)).resolve(strict=False) if raw else DEFAULT_FRONTEND_DIST


def run_dir() -> Path:
    raw = (os.environ.get("AMETRINE_RUN_DIR") or "~/.ametrine/run").strip()
    path = Path(os.path.expanduser(raw))
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        path.chmod(0o700)
    except OSError:
        pass
    return path


def backend_lock_path() -> Path:
    raw = (os.environ.get("AMETRINE_SINGLE_WORKER_LOCK") or "").strip()
    if raw:
        path = Path(os.path.expanduser(raw))
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        return path
    return run_dir() / "backend.lock"


class SingleWorkerLock:
    def __init__(self, path: Path, fd: int):
        self.path = path
        self.fd = fd
        self.released = False

    def release(self) -> None:
        if self.released:
            return
        self.released = True
        try:
            fcntl.flock(self.fd, fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            os.close(self.fd)
        except OSError:
            pass


def acquire_single_worker_lock(path: Optional[Path | str] = None) -> SingleWorkerLock:
    """非阻塞拿独占 flock；已被占用时读出锁里的 pid 并给出可行动错误。

    锁文件与 pid 只是诊断用，真正的互斥由内核 flock 保证：进程崩溃时内核自动释放，
    不会留下需要手工清理的假锁。dev.sh 与 launchd 生产服务共用同一把锁，避免两个
    后端同时改同一份 DB/dsh runtime。
    """
    target = Path(path) if path is not None else backend_lock_path()
    target = Path(os.path.expanduser(str(target)))
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(str(target), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        holder = ""
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            holder = os.read(fd, 64).decode("utf-8", "ignore").strip()
        except OSError:
            pass
        os.close(fd)
        if exc.errno in (errno.EACCES, errno.EAGAIN):
            who = f"（pid {holder}）" if holder else ""
            raise SingleWorkerError(
                f"另一个 Ametrine 后端正在使用同一份数据{who}，单 worker 保护拒绝重复启动。"
                f"锁文件：{target}。先停掉现有实例（./dev.sh down 或 "
                "bash scripts/launchd_ametrine.sh stop）再启动。"
            ) from exc
        raise
    os.ftruncate(fd, 0)
    os.lseek(fd, 0, os.SEEK_SET)
    os.write(fd, f"{os.getpid()}\n".encode("ascii"))
    return SingleWorkerLock(target, fd)


def resolve_frontend_file(dist: Path, rel_path: str) -> Optional[Path]:
    """把 URL 相对路径安全映射到 dist 内文件；拒绝 `..`、绝对路径和逃逸符号链接。"""
    cleaned = (rel_path or "").strip("/")
    if not cleaned or "\x00" in cleaned or "\\" in cleaned:
        return None
    parts = cleaned.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return None
    root = dist.resolve(strict=False)
    candidate = (root / cleaned).resolve(strict=False)
    try:
        if not candidate.is_relative_to(root):
            return None
    except ValueError:
        return None
    if not candidate.is_file():
        return None
    return candidate


def _cache_headers(rel_path: str) -> dict[str, str]:
    if rel_path.startswith("assets/"):
        return {"Cache-Control": "public, max-age=31536000, immutable"}
    if rel_path == "mobile-sw.js":
        # Service Worker 必须每次取最新（快速失效），并允许控制根作用域（无 fetch 拦截）。
        return {
            "Cache-Control": "no-cache, must-revalidate",
            "Service-Worker-Allowed": "/",
        }
    return {"Cache-Control": "no-cache, must-revalidate"}


def _media_type_for(rel_path: str) -> str | None:
    if rel_path.endswith(".webmanifest"):
        return "application/manifest+json"
    return None


def serve_frontend(full_path: str):
    """根路径与 SPA 回退。

    - 开发模式：`/` 仍跳 `/docs`，其余未匹配路径 404（vite 在 :8000 托管页面）。
    - 生产模式：dist 内文件直出；`assets/*` 缺失 404；其余深链接回 index.html。
    API/健康检查/文档路径不会落到这里（显式路由优先，未知 API 仍返回 404）。
    """
    rel = (full_path or "").lstrip("/")
    if rel == "":
        if not production_mode():
            return RedirectResponse("/docs")
    else:
        first = rel.split("/", 1)[0]
        if first in ("api", "health", "docs", "redoc", "openapi.json", "static", "oauth2-redirect"):
            raise HTTPException(status_code=404, detail="Not Found")
        if not production_mode():
            raise HTTPException(status_code=404, detail="Not Found")

    dist = frontend_dist_dir()
    if rel:
        found = resolve_frontend_file(dist, rel)
        if found is not None:
            media_type = _media_type_for(rel)
            if media_type:
                return FileResponse(
                    found, media_type=media_type, headers=_cache_headers(rel)
                )
            return FileResponse(found, headers=_cache_headers(rel))
        if rel.startswith("assets/"):
            raise HTTPException(status_code=404, detail="Not Found")
    index = dist / "index.html"
    if not index.is_file():
        raise HTTPException(
            status_code=503,
            detail=f"前端生产构建产物不存在：{index}；先运行 cd apps/frontend && pnpm build",
        )
    return FileResponse(
        index,
        media_type="text/html",
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
            "Pragma": "no-cache",
        },
    )
