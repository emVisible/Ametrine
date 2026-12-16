"""PA M2 任务工作区：独立 git worktree + 一次性 prepare 命令（无凭据环境）。"""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path
from typing import Any

from src.build import lock
from src.middleware.logger import config_logger


class PrepareError(Exception):
    def __init__(self, message: str, detail: dict[str, Any] | None = None):
        super().__init__(message)
        self.message = message
        self.detail = detail or {}


def _git_env() -> dict[str, str]:
    return {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin:/usr/sbin:/sbin"),
        "HOME": os.environ.get("HOME", "/tmp"),
        "LANG": os.environ.get("LANG", "en_US.UTF-8"),
        "LC_ALL": os.environ.get("LC_ALL", os.environ.get("LANG", "en_US.UTF-8")),
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "Ametrine PA",
        "GIT_AUTHOR_EMAIL": "pa@ametrine.local",
        "GIT_COMMITTER_NAME": "Ametrine PA",
        "GIT_COMMITTER_EMAIL": "pa@ametrine.local",
    }


def git(root: Path, *args: str, timeout: float = 60.0) -> tuple[int, str, str]:
    proc = subprocess.run(
        ["git", "-C", str(root), "-c", "core.pager=cat", *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        env=_git_env(),
        check=False,
    )
    return proc.returncode, proc.stdout, proc.stderr


def is_git_repo(root: Path) -> bool:
    rc, out, _ = git(root, "rev-parse", "--is-inside-work-tree")
    return rc == 0 and out.strip() == "true"


def worktree_dir_for(base_root: Path, base_slug: str, task_id: str) -> Path:
    """选择位于项目根白名单内的独立 worktree 目录。"""
    short = str(task_id).replace("-", "")[:8]
    roots = lock.project_roots()
    candidates = [
        base_root.parent / ".ametrine-worktrees" / (base_slug or "project") / short,
        lock.projects_root() / ".worktrees" / (base_slug or "project") / short,
    ]
    for candidate in candidates:
        resolved = candidate.resolve(strict=False)
        if resolved == base_root.resolve():
            continue
        if any(resolved.is_relative_to(root) and resolved != root for root in roots):
            return resolved
    # 测试或自定义根：落在第一个允许根下，仍受沙箱边界约束
    if roots:
        return (roots[0] / ".ametrine-worktrees" / (base_slug or "project") / short).resolve()
    raise PrepareError("没有可用的项目根白名单，无法创建任务 worktree")


def create_worktree(base_root: Path, target: Path, base_ref: str = "HEAD") -> dict[str, Any]:
    if not is_git_repo(base_root):
        raise PrepareError(f"项目不是 git 仓库，无法创建 worktree：{base_root}")
    target.parent.mkdir(parents=True, exist_ok=True)
    ready = subprocess.run(
        ["git", "-C", str(base_root), "rev-parse", "--verify", (base_ref or "HEAD") + "^{commit}"],
        capture_output=True,
        text=True,
        env=_git_env(),
        timeout=30,
        check=False,
    )
    if ready.returncode != 0:
        raise PrepareError(
            f"基线不存在：{base_ref}",
            {"stderr": ready.stderr[-500:]},
        )
    rc, out, err = git(
        base_root,
        "worktree",
        "add",
        "--detach",
        str(target),
        base_ref or "HEAD",
    )
    if rc != 0:
        raise PrepareError(
            f"git worktree add 失败：{(err or out).strip()[:300]}",
            {"exit_code": rc, "stderr": err[-500:], "stdout": out[-500:]},
        )
    _, self_dir, _ = git(target, "rev-parse", "--show-toplevel")
    return {
        "target": str(target),
        "base_root": str(base_root),
        "base_ref": base_ref or "HEAD",
        "toplevel": self_dir.strip(),
    }


def task_env(
    *,
    task_id: str,
    task_title: str,
    project_id: str,
    project_name: str,
    task_dir: Path,
    repo_root: Path,
    workspace_mode: str,
    base_ref: str = "HEAD",
    user_id: int | None = None,
) -> dict[str, str]:
    """只含运行环境白名单 + 项目/任务/目录/仓库元数据，不含任何凭据。"""
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin:/usr/sbin:/sbin"),
        "HOME": os.environ.get("HOME", "/tmp"),
        "LANG": os.environ.get("LANG", "en_US.UTF-8"),
        "LC_ALL": os.environ.get("LC_ALL", os.environ.get("LANG", "en_US.UTF-8")),
        "TERM": os.environ.get("TERM", "dumb"),
        "TMPDIR": os.environ.get("TMPDIR", "/tmp"),
        "AMETRINE_PA_TASK_ID": str(task_id),
        "AMETRINE_PA_TASK_TITLE": str(task_title)[:200],
        "AMETRINE_PA_PROJECT_ID": str(project_id),
        "AMETRINE_PA_PROJECT_NAME": str(project_name),
        "AMETRINE_PA_TASK_DIR": str(task_dir),
        "AMETRINE_PA_WORKTREE": str(task_dir),
        "AMETRINE_PA_REPO_ROOT": str(repo_root),
        "AMETRINE_PA_BASE_REF": str(base_ref or "HEAD"),
        "AMETRINE_PA_WORKSPACE_MODE": str(workspace_mode),
    }
    if user_id is not None:
        env["AMETRINE_PA_USER_ID"] = str(user_id)
    return env


def run_prepare(
    command: str | list[str] | None,
    *,
    cwd: Path,
    env: dict[str, str],
    timeout: float = 120.0,
) -> dict[str, Any]:
    """prepare 命令只调用一次；失败/超时由调用方标失败，不自动重试。"""
    if not command:
        return {"status": "skipped", "command": "", "exit_code": None, "output": ""}
    started = time.monotonic()
    text = command if isinstance(command, str) else " ".join(str(x) for x in command)
    try:
        proc = subprocess.run(
            command,
            shell=isinstance(command, str),
            cwd=str(cwd),
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        duration = int((time.monotonic() - started) * 1000)
        output = ((proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")).strip()
        return {
            "status": "ok" if proc.returncode == 0 else "failed",
            "command": text[:500],
            "exit_code": proc.returncode,
            "output": output[-2000:],
            "duration_ms": duration,
        }
    except subprocess.TimeoutExpired as exc:
        duration = int((time.monotonic() - started) * 1000)
        output = ((exc.stdout or "") + ("\n" + (exc.stderr or "") if exc.stderr else "")).strip()
        return {
            "status": "failed",
            "command": text[:500],
            "exit_code": None,
            "output": (output[-1800:] + f"\n[timeout after {timeout}s]")[:2000],
            "duration_ms": duration,
            "timeout": True,
        }
    except Exception as exc:  # noqa: BLE001
        config_logger.warning("pa prepare command failed to launch: %s", exc)
        return {
            "status": "failed",
            "command": text[:500],
            "exit_code": None,
            "output": f"launch error: {type(exc).__name__}: {exc}"[:2000],
            "duration_ms": int((time.monotonic() - started) * 1000),
        }
