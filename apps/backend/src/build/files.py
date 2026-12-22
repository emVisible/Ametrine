"""Build 工作区文件与 Git 操作：全部路径校验项目根，所有 git 调用参数化。"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

MAX_TREE_DEPTH = 4
MAX_TREE_NODES = 500
MAX_CONTENT_BYTES = 512 * 1024
MAX_RAW_BYTES = 25 * 1024 * 1024
MAX_DIFF_BYTES = 256 * 1024
SKIP_DIRS = {".git", "node_modules", ".venv", "__pycache__", ".dsh", ".plugin-manager", ".next", "dist", "build"}
SKIP_DIR_PREFIXES = (".venv-", ".venv_")
SKIP_FILES = {".DS_Store", "Thumbs.db"}
PREVIEW_MIME_BY_SUFFIX = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".ico": "image/x-icon",
    ".avif": "image/avif",
    ".svg": "image/svg+xml",
    ".pdf": "application/pdf",
}


class WorkspaceError(Exception):
    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _check_no_symlink(root: Path, relative: str) -> Path:
    rel = (relative or "").strip().replace("\\", "/")
    if "\x00" in rel:
        raise WorkspaceError(422, "路径不合法")
    if rel.startswith("/") or rel.startswith("~"):
        raise WorkspaceError(422, "只接受项目内相对路径")
    parts = [part for part in rel.split("/") if part not in ("", ".")]
    if any(part == ".." for part in parts):
        raise WorkspaceError(422, "路径不能越过项目根")
    current = root
    for part in parts:
        current = current / part
        if current.is_symlink():
            raise WorkspaceError(422, "项目内符号链接不允许通过此接口访问")
    try:
        resolved = current.resolve(strict=False)
    except OSError as exc:
        raise WorkspaceError(422, f"路径无法解析：{exc}") from exc
    if not resolved.is_relative_to(root):
        raise WorkspaceError(422, "路径越过项目根")
    return current


def _root(workspace) -> Path:
    raw = getattr(workspace, "root_path", "") or getattr(workspace, "path", "")
    root = Path(raw).expanduser().resolve()
    if not root.is_dir():
        raise WorkspaceError(404, "项目根目录不存在")
    return root


def read_tree(workspace, relative: str = "") -> dict[str, Any]:
    root = _root(workspace)
    base = _check_no_symlink(root, relative)
    if not base.exists() or not base.is_dir():
        raise WorkspaceError(404, "目录不存在")
    count = 0

    def walk(path: Path, depth: int) -> list[dict[str, Any]]:
        nonlocal count
        children: list[dict[str, Any]] = []
        try:
            entries = sorted(path.iterdir(), key=lambda item: (not item.is_dir(), item.name.lower()))
        except OSError:
            return children
        for entry in entries:
            if count >= MAX_TREE_NODES:
                break
            if entry.is_symlink():
                continue
            if entry.is_dir() and (
                entry.name in SKIP_DIRS or entry.name.startswith(SKIP_DIR_PREFIXES)
            ):
                continue
            if entry.is_file() and entry.name in SKIP_FILES:
                continue
            rel = str(entry.relative_to(root))
            if entry.is_dir():
                count += 1
                children.append(
                    {
                        "path": rel,
                        "name": entry.name,
                        "kind": "dir",
                        "children": walk(entry, depth + 1) if depth < MAX_TREE_DEPTH else [],
                    }
                )
            elif entry.is_file():
                count += 1
                try:
                    size = entry.stat().st_size
                except OSError:
                    size = 0
                children.append(
                    {"path": rel, "name": entry.name, "kind": "file", "size": size}
                )
        return children

    return {
        "root": str(root),
        "path": str(base.relative_to(root)) if base != root else "",
        "children": walk(base, 0),
        "truncated": count >= MAX_TREE_NODES,
    }


def read_content(workspace, relative: str) -> dict[str, Any]:
    root = _root(workspace)
    if not (relative or "").strip():
        raise WorkspaceError(422, "需要文件路径")
    target = _check_no_symlink(root, relative)
    if not target.exists() or not target.is_file():
        raise WorkspaceError(404, "文件不存在")
    try:
        size = target.stat().st_size
    except OSError as exc:
        raise WorkspaceError(422, f"无法读取文件：{exc}") from exc
    if size > 20 * 1024 * 1024:
        return {"path": relative, "size": size, "binary": True, "truncated": True, "content": None}
    raw = target.read_bytes()[:MAX_CONTENT_BYTES]
    truncated = size > len(raw)
    if b"\x00" in raw:
        return {"path": relative, "size": size, "binary": True, "truncated": truncated, "content": None}
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return {"path": relative, "size": size, "binary": True, "truncated": truncated, "content": None}
    return {"path": relative, "size": size, "binary": False, "truncated": truncated, "content": text}


def read_raw(workspace, relative: str) -> dict[str, Any]:
    """读取可直接内联预览的二进制文件（图片/PDF）原始字节，拒绝其他类型与过大文件。"""
    target = resolve_workspace_file(workspace, relative)
    mime = PREVIEW_MIME_BY_SUFFIX.get(target.suffix.lower())
    if mime is None:
        raise WorkspaceError(415, "该文件类型不支持直接预览")
    try:
        size = target.stat().st_size
    except OSError as exc:
        raise WorkspaceError(422, f"无法读取文件：{exc}") from exc
    if size > MAX_RAW_BYTES:
        raise WorkspaceError(413, "文件过大，无法在页面中预览")
    try:
        content = target.read_bytes()
    except OSError as exc:
        raise WorkspaceError(422, f"无法读取文件：{exc}") from exc
    return {"content": content, "media_type": mime, "size": size}


def _git(root: Path, args: list[str], *, timeout: float = 20.0) -> tuple[int, str, str]:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_NOSYSTEM": "1", "GIT_PAGER": "cat"}
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "-c", "core.pager=cat", *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
            check=False,
        )
    except FileNotFoundError as exc:
        raise WorkspaceError(503, "本机未安装 git") from exc
    except subprocess.TimeoutExpired as exc:
        raise WorkspaceError(504, "git 命令超时") from exc
    return proc.returncode, proc.stdout, proc.stderr


def _is_repo(root: Path) -> bool:
    if not (root / ".git").exists() and not (root.parent / ".git").exists():
        # root 可能是某个 git 仓库的子目录；让 git 自己判定
        pass
    rc, out, _err = _git(root, ["rev-parse", "--is-inside-work-tree"])
    return rc == 0 and out.strip() == "true"


def _repo_prefix(root: Path) -> str:
    """workspace 作为 git 仓库子目录时，repo 根相对路径前缀（以 / 结尾）。"""
    rc, out, _err = _git(root, ["rev-parse", "--show-toplevel"])
    if rc != 0 or not out.strip():
        return ""
    try:
        relative = root.resolve().relative_to(Path(out.strip()).resolve())
    except ValueError:
        return ""
    text = str(relative)
    return "" if text in ("", ".") else text.rstrip("/") + "/"


def git_status(workspace) -> dict[str, Any]:
    root = _root(workspace)
    if not _is_repo(root):
        return {"is_repo": False, "branch": "", "files": [], "log": [], "dirty": False}
    prefix = _repo_prefix(root)
    _, branch_out, _ = _git(root, ["rev-parse", "--abbrev-ref", "HEAD"])
    branch = branch_out.strip()
    _, status_out, _ = _git(root, ["status", "--porcelain=v1", "--", "."])
    files: list[dict[str, str]] = []
    for line in status_out.splitlines():
        if len(line) < 4:
            continue
        code = line[:2].strip() or "?"
        path = line[3:].strip()
        if " -> " in path:
            path = path.split(" -> ", 1)[1]
        if prefix:
            if not path.startswith(prefix):
                continue
            path = path[len(prefix) :]
        files.append({"status": code, "path": path})
    status_args = ["log", "-n", "20", "--pretty=format:%h%x1f%an%x1f%aI%x1f%s"]
    if prefix:
        status_args += ["--", "."]
    _, log_out, _ = _git(root, status_args)
    log = []
    for line in log_out.splitlines():
        parts = line.split("\x1f")
        if len(parts) == 4:
            log.append({"hash": parts[0], "author": parts[1], "date": parts[2], "subject": parts[3]})
    return {
        "is_repo": True,
        "branch": branch,
        "files": files,
        "dirty": bool(files),
        "log": log,
    }


def _untracked(root: Path, relative: str) -> bool:
    rc, out, _ = _git(root, ["ls-files", "--error-unmatch", "--", relative])
    return rc != 0 or not out.strip()


def file_diff(workspace, relative: str | None = None, base: str = "HEAD") -> dict[str, Any]:
    root = _root(workspace)
    if not _is_repo(root):
        raise WorkspaceError(409, "项目不是 git 仓库")
    if base not in ("HEAD", "index", "") and (
        not base
        or base.startswith("-")
        or any(
            ch not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._/-~^"
            for ch in base
        )
    ):
        raise WorkspaceError(422, "基线不合法")
    base_ref = base or "HEAD"
    rel: str | None = None
    if relative:
        target = _check_no_symlink(root, relative)
        if not target.exists() and _untracked(root, relative):
            raise WorkspaceError(404, "文件不存在")
        rel = relative.strip()
    args = ["diff", "--no-color", "--no-ext-diff"]
    if base_ref == "index":
        args = ["diff", "--cached", "--no-color", "--no-ext-diff"]
    else:
        args += [base_ref]
    if rel:
        if base_ref != "index" and _untracked(root, rel):
            target = _check_no_symlink(root, rel)
            if target.exists() and target.is_file():
                raw = target.read_bytes()
                if b"\x00" in raw[:4096]:
                    return {"path": rel, "diff": "", "untracked": True, "binary": True}
                try:
                    text = raw.decode("utf-8")
                except UnicodeDecodeError:
                    return {"path": rel, "diff": "", "untracked": True, "binary": True}
                lines = text.splitlines()
                diff = "\n".join([f"diff --git a/{rel} b/{rel}", "new file mode 100644", "--- /dev/null", f"+++ b/{rel}", "@@ -0,0 +1,%d @@" % len(lines), *(f"+{line}" for line in lines)])
                return {"path": rel, "diff": diff[:MAX_DIFF_BYTES], "untracked": True, "binary": False}
            return {"path": rel, "diff": "", "untracked": True, "binary": False}
        args += ["--", rel]
    else:
        args += ["--", "."]
    rc, out, err = _git(root, args)
    if rc not in (0, 1):
        raise WorkspaceError(422, (err or "git diff 失败").strip()[:300])
    return {"path": rel or "", "diff": out[:MAX_DIFF_BYTES], "untracked": False, "binary": False}


def git_diff(workspace, relative: str | None = None, base: str = "HEAD") -> dict[str, Any]:
    return file_diff(workspace, relative, base)


def git_commit(workspace, message: str, *, confirm: bool = False) -> dict[str, Any]:
    if confirm is not True:
        raise WorkspaceError(422, "提交需要 confirm=true 二次确认")
    text = (message or "").strip()
    if not text or len(text) > 2000:
        raise WorkspaceError(422, "提交说明不能为空且不超过 2000 字")
    root = _root(workspace)
    if not _is_repo(root):
        raise WorkspaceError(409, "项目不是 git 仓库")
    rc, _out, err = _git(root, ["add", "-A", "--", "."])
    if rc != 0:
        raise WorkspaceError(422, (err or "git add 失败").strip()[:300])
    rc, _out, _err = _git(root, ["diff", "--cached", "--quiet"])
    if rc == 0:
        raise WorkspaceError(409, "没有可提交的变更")
    rc, out, err = _git(root, ["commit", "-m", text, "--", "."])
    if rc != 0:
        raise WorkspaceError(422, (err or out or "git commit 失败").strip()[:400])
    _, sha, _ = _git(root, ["rev-parse", "HEAD"])
    return {"ok": True, "commit": sha.strip(), "message": text}


def resolve_workspace_file(workspace, relative: str) -> Path:
    root = _root(workspace)
    if not (relative or "").strip():
        raise WorkspaceError(422, "需要文件路径")
    target = _check_no_symlink(root, relative)
    if not target.exists() or not target.is_file():
        raise WorkspaceError(404, "文件不存在")
    return target


def restore_workspace_content(workspace, relative: str, data: bytes) -> dict[str, Any]:
    """把版本快照字节安全写回工作区：拒绝符号链接/越界，同目录临时文件原子替换。"""
    root = _root(workspace)
    rel = (relative or "").strip()
    if not rel:
        raise WorkspaceError(422, "需要文件路径")
    target = _check_no_symlink(root, rel)
    if target.exists() and target.is_dir():
        raise WorkspaceError(422, "目标路径是目录，不能写入产物内容")
    tmp: Path | None = None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.parent.resolve().is_relative_to(root):
            raise WorkspaceError(422, "路径越过项目根")
        tmp = target.with_name(f".{target.name}.restore-{os.getpid()}-{hashlib.sha256(data).hexdigest()[:8]}.tmp")
        tmp.write_bytes(data)
        os.replace(tmp, target)
        tmp = None
    except WorkspaceError:
        raise
    except OSError as exc:
        raise WorkspaceError(500, f"写入工作区失败：{exc}") from exc
    finally:
        if tmp is not None:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
    return {
        "ok": True,
        "path": rel,
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }


def reveal_in_finder(workspace, relative: str = "") -> dict[str, Any]:
    """仅在 macOS 本机用 Finder 显示工作区文件或打开目录；不执行文件本身。"""
    root = _root(workspace)
    rel = (relative or "").strip()
    if rel:
        target = _check_no_symlink(root, rel)
        if not target.exists():
            raise WorkspaceError(404, "文件或目录不存在")
    else:
        target = root
    if sys.platform != "darwin" or shutil.which("open") is None:
        raise WorkspaceError(501, "仅 macOS 本机支持在 Finder 中显示")
    # 文件：打开所在目录并选中；目录：直接用 Finder 打开该目录。
    command = ["open", str(target)] if target.is_dir() else ["open", "-R", str(target)]
    try:
        proc = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except FileNotFoundError as exc:
        raise WorkspaceError(501, "本机没有 open 命令") from exc
    except subprocess.TimeoutExpired as exc:
        raise WorkspaceError(504, "打开 Finder 超时") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or "打开 Finder 失败").strip()[:200]
        raise WorkspaceError(502, detail)
    return {"ok": True, "path": rel}


def read_text_for_context(workspace, relative: str, *, max_bytes: int = 12000) -> tuple[str, str, bool]:
    root = _root(workspace)
    target = _check_no_symlink(root, relative)
    if not target.exists() or not target.is_file():
        raise WorkspaceError(404, "文件不存在")
    raw_all = target.read_bytes()
    digest = hashlib.sha256(raw_all).hexdigest()
    if b"\x00" in raw_all[:4096]:
        return "", digest, True
    try:
        text = raw_all.decode("utf-8")
    except UnicodeDecodeError:
        return "", digest, True
    return text[:max_bytes], digest, len(raw_all) > max_bytes
