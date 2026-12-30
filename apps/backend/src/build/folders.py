"""宿主原生文件夹选择 + 允许根内的只读目录浏览器（无路径手填的替代通道）。

原生选择器只在桌面宿主可用：macOS 走 `osascript choose folder`，Linux 尝试
zenity/kdialog，Windows 走 PowerShell；超时、取消、并发与无 GUI 都有明确结果，
且选择结果仍需由 create_workspace/local_refs/tenant root policy 做权威校验。
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path
from typing import Any, Callable, Sequence

import anyio
from fastapi import HTTPException

DEFAULT_PICK_TIMEOUT = 180.0
MAX_BROWSE_ENTRIES = 200
_pick_active = False


class PickerUnavailable(Exception):
    pass


class PickerBusy(Exception):
    pass


class PickerTimeout(Exception):
    pass


class PickerFailed(Exception):
    pass


def _timeout_seconds() -> float:
    raw = os.environ.get("AMETRINE_FOLDER_PICK_TIMEOUT")
    if not raw:
        return DEFAULT_PICK_TIMEOUT
    try:
        value = float(raw)
    except ValueError:
        return DEFAULT_PICK_TIMEOUT
    return value if value > 0 else DEFAULT_PICK_TIMEOUT


def native_picker_argv(
    platform: str | None = None,
    env: dict[str, str] | None = None,
    which: Callable[[str], str | None] | None = None,
) -> list[str] | None:
    platform = platform or sys.platform
    env = os.environ if env is None else env
    which = which or shutil.which
    if platform == "darwin":
        osascript = which("osascript")
        return [osascript or "osascript", "-e", 'POSIX path of (choose folder with prompt "选择工作区文件夹")']
    if platform.startswith("linux"):
        if not env.get("DISPLAY") and not env.get("WAYLAND_DISPLAY"):
            return None
        zenity = which("zenity")
        if zenity:
            return [zenity, "--file-selection", "--directory", "--title=选择工作区文件夹"]
        kdialog = which("kdialog")
        if kdialog:
            return [kdialog, "--getexistingdirectory", str(Path.home())]
        return None
    if platform.startswith("win"):
        return [
            "powershell",
            "-NoProfile",
            "-Command",
            "Add-Type -AssemblyName System.Windows.Forms; "
            "$d = New-Object System.Windows.Forms.FolderBrowserDialog; "
            "if ($d.ShowDialog() -eq 'OK') { Write-Output $d.SelectedPath } else { exit 2 }",
        ]
    return None


async def _run_command(argv: Sequence[str], timeout: float) -> tuple[int, str, str]:
    try:
        process = await anyio.open_process(
            list(argv),
            stdout=-1,
            stderr=-1,
        )
    except (FileNotFoundError, PermissionError) as exc:
        raise PickerUnavailable() from exc
    try:
        with anyio.fail_after(timeout):
            stdout, stderr = await process.communicate()
    except TimeoutError as exc:
        with anyio.CancelScope(shield=True):
            try:
                process.kill()
                await process.wait()
            except Exception:  # noqa: BLE001
                pass
        raise PickerTimeout() from exc
    code = int(process.returncode or 0)
    return (
        code,
        stdout.decode("utf-8", errors="replace") if stdout else "",
        stderr.decode("utf-8", errors="replace") if stderr else "",
    )


def _looks_cancelled(code: int, text: str) -> bool:
    lowered = text.casefold()
    if "user canceled" in lowered or "user cancelled" in lowered or "(-128)" in text:
        return True
    if code == 1 and "zenity" in lowered:
        return True
    if code == 2 and not lowered.strip():
        return True
    return "cancel" in lowered and code != 0


async def pick_folder_native(
    *,
    runner: Callable[[Sequence[str], float], Any] | None = None,
    timeout: float | None = None,
) -> dict[str, Any]:
    """调用宿主目录选择器；并发请求单飞，取消返回 cancelled，不可用抛 PickerUnavailable。"""
    global _pick_active
    if _pick_active:
        raise PickerBusy()
    argv = native_picker_argv()
    if not argv:
        raise PickerUnavailable()
    _pick_active = True
    wait_seconds = timeout if timeout is not None else _timeout_seconds()
    try:
        run = runner or _run_command
        try:
            with anyio.fail_after(wait_seconds + 5):
                result = await run(argv, wait_seconds)
        except TimeoutError as exc:
            raise PickerTimeout() from exc
        code, stdout, stderr = result
        text = f"{stdout}\n{stderr}"
        if int(code) != 0:
            if _looks_cancelled(int(code), text):
                return {"status": "cancelled"}
            detail = (stderr or stdout or "").strip().splitlines()
            raise PickerFailed(detail[0][:200] if detail else "无法打开目录选择器")
        raw_path = next((line.strip() for line in stdout.splitlines() if line.strip()), "")
        if not raw_path:
            return {"status": "cancelled"}
        chosen = Path(os.path.expanduser(raw_path))
        try:
            resolved = chosen.resolve(strict=True)
        except (FileNotFoundError, OSError) as exc:
            raise PickerFailed(f"所选文件夹不存在或无法访问：{raw_path}") from exc
        if not resolved.is_dir():
            raise PickerFailed("所选路径不是文件夹")
        return {
            "status": "selected",
            "path": str(resolved),
            "name": resolved.name or str(resolved),
        }
    finally:
        _pick_active = False


def reset_picker_state() -> None:
    global _pick_active
    _pick_active = False


def _within_roots(target: Path, roots: Sequence[Path]) -> Path | None:
    for root in roots:
        if target == root or target.is_relative_to(root):
            return root
    return None


def browse_directories(
    roots: Sequence[Path], path: str = "", *, max_entries: int = MAX_BROWSE_ENTRIES
) -> dict[str, Any]:
    """只读逐层列出目录：仅允许 roots 下的真实目录，不跟随符号链接。"""
    resolved_roots: list[Path] = []
    for root in roots:
        try:
            candidate = Path(root).resolve(strict=True)
        except (FileNotFoundError, OSError):
            continue
        if candidate.is_dir() and candidate not in resolved_roots:
            resolved_roots.append(candidate)
    if not resolved_roots:
        return {"path": "", "parent": None, "entries": [], "roots": [], "truncated": False}
    raw = str(path or "").strip()
    if not raw:
        entries = [
            {"name": root.name or str(root), "path": str(root)}
            for root in resolved_roots[:max_entries]
        ]
        return {
            "path": "",
            "parent": None,
            "entries": entries,
            "roots": [str(root) for root in resolved_roots],
            "truncated": len(resolved_roots) > max_entries,
        }
    try:
        target = Path(os.path.expanduser(raw)).resolve(strict=True)
    except (FileNotFoundError, OSError) as exc:
        raise HTTPException(status_code=404, detail="文件夹不存在或无法访问") from exc
    if not target.is_dir():
        raise HTTPException(status_code=422, detail="路径不是文件夹")
    root = _within_roots(target, resolved_roots)
    if root is None:
        raise HTTPException(status_code=403, detail="只能在允许根目录内浏览文件夹")
    parent: str | None = None
    if target != root:
        parent_path = target.parent.resolve(strict=True)
        if _within_roots(parent_path, resolved_roots) is not None:
            parent = str(parent_path)
    entries: list[dict[str, str]] = []
    truncated = False
    try:
        iterator = os.scandir(target)
    except OSError as exc:
        raise HTTPException(status_code=422, detail=f"无法读取文件夹：{exc.strerror or exc}") from exc
    with iterator:
        names: list[str] = []
        for entry in iterator:
            try:
                if entry.is_symlink():
                    continue
                if not entry.is_dir(follow_symlinks=False):
                    continue
            except OSError:
                continue
            if entry.name.startswith("."):
                continue
            names.append(entry.name)
    names.sort(key=lambda item: (item.casefold(), item))
    if len(names) > max_entries:
        truncated = True
        names = names[:max_entries]
    for name in names:
        entries.append({"name": name, "path": str(target / name)})
    return {
        "path": str(target),
        "parent": parent,
        "entries": entries,
        "roots": [str(root) for root in resolved_roots],
        "truncated": truncated,
    }
