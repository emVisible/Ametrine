"""dsh 内核生命周期（内核层）：安装、版本指针、检查更新、回滚与自动更新策略。

分层边界：
- 内核层（本模块）：只管理上游 ``@deepseek-ai/dsh`` 运行时与 ``~/.ametrine/dsh/kernel.json``；
  不依赖 KB、PA 或 Build 业务代码。
- 接入层（``src/build`` + ``apps/dsh-bundle``）：把 dsh 原生能力接进 Ametrine。
- 产品层（``src/pa``、``src/personal`` 等）：在接入层之上添加 PA 与知识库能力。

``config/dsh-lock.json`` 定义随仓库交付的默认版本与运行时根目录；运行中实际使用的版本
由内核状态文件的 ``active_version`` 指针决定（没有指针或指针失效时回落锁文件版本）。
每次切换前新运行时必须通过 ``scripts/selfcheck_dsh.py`` 接入自检；失败不切换指针。
"""

from __future__ import annotations

import asyncio
import copy
import json
import os
import re
import secrets
import shutil
import sys
import time
from datetime import datetime, timezone
from functools import cmp_to_key
from pathlib import Path
from typing import Any, Awaitable, Callable

import httpx

from src.middleware.logger import config_logger

REPO_ROOT = Path(__file__).resolve().parents[4]
LOCK_PATH = REPO_ROOT / "config" / "dsh-lock.json"
NPM_PACKAGE = "@deepseek-ai/dsh"
REGISTRY_URL = f"https://registry.npmjs.org/{NPM_PACKAGE.replace('/', '%2F')}"
CHECK_TTL_SECONDS = 600.0
SELFCHECK_TIMEOUT_SECONDS = 420.0
NPM_INSTALL_TIMEOUT_SECONDS = 600.0
AUTO_UPDATE_RETRY_SECONDS = 86400.0
VALIDATION_MARKER = ".ametrine-validated"

_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$")

_DEFAULT_STATE: dict[str, Any] = {
    "active_version": None,
    "previous_version": None,
    "auto_update": False,
    "latest_version": None,
    "versions": [],
    "last_checked_at": None,
    "last_check_error": None,
    "last_update": None,
    "last_auto_attempt": None,
}


class KernelError(RuntimeError):
    """内核层可预期的操作失败（HTTP 层转成 409/422/503）。"""


def iso_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _parse_iso(raw: str | None) -> float | None:
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw).timestamp()
    except ValueError:
        return None


def lock_config() -> dict[str, Any]:
    return json.loads(LOCK_PATH.read_text(encoding="utf-8"))


def dsh_root() -> Path:
    raw = os.environ.get("AMETRINE_DSH_ROOT")
    if raw:
        return Path(os.path.expanduser(raw))
    return Path(os.path.expanduser(str(lock_config()["runtime"]["root"]))).parent


def runtimes_root() -> Path:
    if os.environ.get("AMETRINE_DSH_ROOT"):
        return dsh_root() / "runtimes"
    return Path(os.path.expanduser(str(lock_config()["runtime"]["root"])))


def state_path() -> Path:
    return dsh_root() / "kernel.json"


def runtime_dir(version: str) -> Path:
    return runtimes_root() / version


def runtime_bin(version: str) -> Path:
    return runtime_dir(version) / str(lock_config()["runtime"]["bin"])


def package_json_path(version: str) -> Path:
    return runtime_dir(version) / "node_modules" / "@deepseek-ai" / "dsh" / "package.json"


def _dir_version(path: Path) -> str | None:
    pkg = path / "node_modules" / "@deepseek-ai" / "dsh" / "package.json"
    try:
        return str(json.loads(pkg.read_text(encoding="utf-8")).get("version") or "") or None
    except Exception:  # noqa: BLE001
        return None


def _bin_exists(path: Path) -> bool:
    try:
        return (path / str(lock_config()["runtime"]["bin"])).exists()
    except Exception:  # noqa: BLE001
        return False


def version_installed(version: str) -> bool:
    path = runtime_dir(version)
    return _bin_exists(path) and _dir_version(path) == version


def _validated(version: str) -> bool:
    marker = runtime_dir(version) / VALIDATION_MARKER
    try:
        return marker.read_text(encoding="utf-8").strip() == version
    except OSError:
        return False


def read_state() -> dict[str, Any]:
    path = state_path()
    data: dict[str, Any] = {}
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            data = loaded
    except FileNotFoundError:
        pass
    except Exception as exc:  # noqa: BLE001 损坏的状态文件不能拖垮内核层
        config_logger.warning("dsh kernel state unreadable (%s): %s", path, exc)
    state = copy.deepcopy(_DEFAULT_STATE)
    state.update(data)
    if not isinstance(state.get("versions"), list):
        state["versions"] = []
    return state


def write_state(state: dict[str, Any]) -> None:
    path = state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".tmp-{secrets.token_hex(4)}")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def active_version() -> str:
    """当前生效的版本：状态指针有效则用指针，否则回落锁文件版本。"""
    state = read_state()
    candidate = state.get("active_version")
    if isinstance(candidate, str) and candidate and version_installed(candidate):
        return candidate
    return str(lock_config()["version"])


def installed_versions() -> list[str]:
    root = runtimes_root()
    if not root.is_dir():
        return []
    found: list[str] = []
    for entry in root.iterdir():
        if not entry.is_dir() or entry.name.startswith("."):
            continue
        if _bin_exists(entry) and _dir_version(entry) == entry.name:
            found.append(entry.name)
    found.sort(key=cmp_to_key(compare_versions), reverse=True)
    return found


def _parse_version(raw: str) -> tuple[list[int], list[int | str]]:
    text = raw.strip().lstrip("v=")
    text = text.split("+", 1)[0]
    main, sep, pre = text.partition("-")
    main_parts: list[int] = []
    for part in main.split(".")[:3]:
        main_parts.append(int(part) if part.isdigit() else 0)
    while len(main_parts) < 3:
        main_parts.append(0)
    pre_parts: list[int | str] = []
    if sep and pre:
        for part in pre.split("."):
            pre_parts.append(int(part) if part.isdigit() else part)
    return main_parts, pre_parts


def compare_versions(left: str, right: str) -> int:
    """semver 比较：预发布版本低于同版本正式版，数字标识按数值比较。"""
    l_main, l_pre = _parse_version(left)
    r_main, r_pre = _parse_version(right)
    for a, b in zip(l_main, r_main):
        if a != b:
            return 1 if a > b else -1
    if not l_pre and not r_pre:
        return 0
    if not l_pre:
        return 1
    if not r_pre:
        return -1
    for a, b in zip(l_pre, r_pre):
        if a == b:
            continue
        if isinstance(a, int) and isinstance(b, int):
            return 1 if a > b else -1
        if isinstance(a, int):
            return -1
        if isinstance(b, int):
            return 1
        return 1 if str(a) > str(b) else -1
    if len(l_pre) == len(r_pre):
        return 0
    return 1 if len(l_pre) > len(r_pre) else -1


def _clean_env() -> dict[str, str]:
    env = dict(os.environ)
    for key in list(env):
        if key.startswith("DSH_") or key.startswith("AMETRINE_"):
            env.pop(key, None)
    return env


def registry_client_kwargs() -> dict[str, Any]:
    """httpx 客户端参数：只透传 HTTP(S) 代理。

    httpx 遇到 ``ALL_PROXY=socks5://...`` 但没装 socksio 会直接 ImportError；
    本机终端可能全局设了 SOCKS。这里显式忽略 SOCKS 代理（直连），HTTP(S) 代理照常保留。
    """
    lower = {key.lower(): value for key, value in os.environ.items()}
    proxy: str | None = None
    for key in ("https_proxy", "http_proxy", "all_proxy"):
        value = (lower.get(key) or "").strip()
        if value.lower().startswith(("http://", "https://")):
            proxy = value
            break
    kwargs: dict[str, Any] = {
        "timeout": 20.0,
        "follow_redirects": True,
        "trust_env": False,
    }
    if proxy:
        kwargs["proxy"] = proxy
    return kwargs


class KernelService:
    def __init__(self) -> None:
        self._op_lock = asyncio.Lock()
        self._operation: dict[str, Any] | None = None
        self._update_task: asyncio.Task | None = None
        self._auto_task: asyncio.Task | None = None
        self._switch_listeners: list[Callable[[str], Awaitable[None] | None]] = []

    # ── 监听器与状态 ──────────────────────────────────────────────────

    def add_switch_listener(
        self, callback: Callable[[str], Awaitable[None] | None]
    ) -> None:
        if callback not in self._switch_listeners:
            self._switch_listeners.append(callback)

    async def _notify_switch(self, version: str) -> None:
        for callback in list(self._switch_listeners):
            try:
                result = callback(version)
                if asyncio.iscoroutine(result):
                    await result
            except Exception as exc:  # noqa: BLE001 切换已提交，监听器失败只记录
                config_logger.warning("dsh kernel switch listener failed: %s", exc)

    def _operation_phase(self, phase: str) -> None:
        if self._operation is not None:
            self._operation["phase"] = phase

    async def status(self) -> dict[str, Any]:
        state = read_state()
        active = active_version()
        locked = str(lock_config()["version"])
        latest = state.get("latest_version")
        installed = installed_versions()
        if active not in installed and version_installed(active):
            installed.append(active)
        return {
            "active_version": active,
            "locked_version": locked,
            "previous_version": state.get("previous_version"),
            "runtime_dir": str(runtime_dir(active)),
            "runtime_bin": str(runtime_bin(active)),
            "runtime_present": version_installed(active),
            "installed": [
                {"version": version, "active": version == active, "validated": _validated(version)}
                for version in installed
            ],
            "latest_version": latest,
            "available_versions": list(state.get("versions") or []),
            "update_available": bool(latest and compare_versions(str(latest), active) > 0),
            "auto_update": bool(state.get("auto_update")),
            "last_checked_at": state.get("last_checked_at"),
            "last_check_error": state.get("last_check_error"),
            "operation": dict(self._operation) if self._operation else None,
            "last_update": state.get("last_update"),
        }

    # ── 检查更新 ──────────────────────────────────────────────────────

    async def _fetch_registry(self) -> dict[str, Any]:
        headers = {"Accept": "application/vnd.npm.install-v1+json"}
        async with httpx.AsyncClient(**registry_client_kwargs()) as client:
            response = await client.get(REGISTRY_URL, headers=headers)
            response.raise_for_status()
            data = response.json()
            if not isinstance(data, dict):
                raise KernelError("npm registry 返回了无法识别的数据")
            return data

    async def check_latest(self, *, force: bool = False) -> dict[str, Any]:
        state = read_state()
        if not force and state.get("latest_version") and not state.get("last_check_error"):
            checked = _parse_iso(state.get("last_checked_at"))
            if checked is not None and time.time() - checked < CHECK_TTL_SECONDS:
                return state
        try:
            data = await self._fetch_registry()
            dist_tags = data.get("dist-tags") if isinstance(data.get("dist-tags"), dict) else {}
            latest = dist_tags.get("latest")
            if not isinstance(latest, str) or not _VERSION_RE.match(latest):
                raise KernelError("npm registry 没有提供有效的 latest 版本")
            raw_versions = data.get("versions")
            versions = list(raw_versions.keys()) if isinstance(raw_versions, dict) else []
            versions = [item for item in versions if isinstance(item, str) and _VERSION_RE.match(item)]
            versions.sort(key=cmp_to_key(compare_versions), reverse=True)
            state = read_state()
            state["latest_version"] = latest
            state["versions"] = versions
            state["last_checked_at"] = iso_now()
            state["last_check_error"] = None
            write_state(state)
            return state
        except Exception as exc:  # noqa: BLE001 网络/上游错误落到可见状态里
            message = str(exc) or type(exc).__name__
            state = read_state()
            state["last_check_error"] = message[:400]
            write_state(state)
            raise KernelError(f"检查更新失败：{message}") from exc

    # ── 安装与验证 ────────────────────────────────────────────────────

    @staticmethod
    def _normalize_version(raw: str) -> str:
        version = str(raw or "").strip()
        if not _VERSION_RE.match(version):
            raise KernelError(f"版本号格式不合法：{raw!r}")
        return version

    async def _run_cmd(
        self, argv: list[str], *, cwd: Path | None = None, timeout: float = 60.0, env: dict[str, str] | None = None
    ) -> tuple[int, str, str]:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            cwd=str(cwd) if cwd else None,
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except (asyncio.TimeoutError, TimeoutError):
            proc.kill()
            await proc.wait()
            raise KernelError(f"命令超时：{' '.join(argv[:3])}")
        return (
            proc.returncode or 0,
            (out or b"").decode("utf-8", "replace"),
            (err or b"").decode("utf-8", "replace"),
        )

    async def _npm_install(self, version: str, target: Path) -> None:
        code, out, err = await self._run_cmd(
            [
                "npm",
                "install",
                "--no-audit",
                "--no-fund",
                "--loglevel=error",
                f"{NPM_PACKAGE}@{version}",
            ],
            cwd=target,
            timeout=NPM_INSTALL_TIMEOUT_SECONDS,
            env=os.environ.copy(),
        )
        if code != 0:
            detail = (err or out).strip()[-500:]
            raise KernelError(f"npm 安装 {NPM_PACKAGE}@{version} 失败（rc={code}）：{detail}")

    async def _check_binary_version(self, version: str, base: Path | None = None) -> None:
        runtime_path = base or runtime_dir(version)
        binary = runtime_path / str(lock_config()["runtime"]["bin"])
        if not binary.exists():
            raise KernelError(f"运行时不存在：{binary}")
        code, out, err = await self._run_cmd([str(binary), "--version"], timeout=30.0, env=_clean_env())
        found = out.strip()
        if code != 0 or found != version:
            raise KernelError(f"dsh --version 返回 {found!r}（rc={code}），期望 {version!r}：{err[-200:]}")

    async def _run_selfcheck(self, path: Path, version: str) -> None:
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            str(REPO_ROOT / "scripts" / "selfcheck_dsh.py"),
            "--runtime-dir",
            str(path),
            "--expected-version",
            version,
            cwd=str(REPO_ROOT),
            env=_clean_env(),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=SELFCHECK_TIMEOUT_SECONDS)
        except (asyncio.TimeoutError, TimeoutError):
            proc.kill()
            await proc.wait()
            raise KernelError("升级自检超时")
        text = (out or b"").decode("utf-8", "replace")
        if proc.returncode != 0:
            tail = "\n".join(text.strip().splitlines()[-10:])
            raise KernelError(f"升级自检未通过（rc={proc.returncode}）：{tail[:700]}")

    async def validate_runtime(self, path: Path, version: str) -> None:
        await self._check_binary_version(version, path)
        await self._run_selfcheck(path, version)

    async def _install_runtime(self, version: str) -> Path:
        final = runtime_dir(version)
        if version_installed(version):
            if not _validated(version):
                self._operation_phase("validating")
                await self.validate_runtime(final, version)
                (final / VALIDATION_MARKER).write_text(version + "\n", encoding="utf-8")
            return final
        root = runtimes_root()
        root.mkdir(parents=True, exist_ok=True)
        tmp = root / f".install-{version}-{secrets.token_hex(4)}"
        tmp.mkdir(parents=True, exist_ok=False)
        try:
            self._operation_phase("installing")
            await self._npm_install(version, tmp)
            installed = _dir_version(tmp)
            if installed != version:
                raise KernelError(f"安装后版本是 {installed!r}，期望 {version}")
            self._operation_phase("validating")
            await self.validate_runtime(tmp, version)
            (tmp / VALIDATION_MARKER).write_text(version + "\n", encoding="utf-8")
            self._operation_phase("switching")
            if final.exists():
                trash = root / f".old-{version}-{secrets.token_hex(4)}"
                final.rename(trash)
                try:
                    tmp.rename(final)
                except Exception:
                    trash.rename(final)
                    raise
                shutil.rmtree(trash, ignore_errors=True)
            else:
                tmp.rename(final)
            return final
        except BaseException:
            shutil.rmtree(tmp, ignore_errors=True)
            raise

    # ── 更新 / 回滚 / 自动更新 ─────────────────────────────────────────

    async def update(self, target_version: str | None = None, *, preclaimed: bool = False) -> dict[str, Any]:
        async with self._op_lock:
            if not preclaimed:
                if self._operation is not None:
                    raise KernelError("已有内核操作在进行中")
                self._operation = {
                    "kind": "update",
                    "version": target_version or "latest",
                    "phase": "checking",
                    "started_at": iso_now(),
                }
            assert self._operation is not None
            self._operation["phase"] = "checking"
            try:
                if target_version is None:
                    state = await self.check_latest(force=True)
                    latest = state.get("latest_version")
                    if not latest:
                        raise KernelError("没有可用的最新 dsh 版本")
                    target_version = str(latest)
                target = self._normalize_version(target_version)
                self._operation["version"] = target
                current = active_version()
                if target == current and version_installed(target):
                    state = read_state()
                    state["last_update"] = {
                        "status": "ok",
                        "kind": "update",
                        "version": target,
                        "previous": current,
                        "at": iso_now(),
                        "error": None,
                        "message": "已在使用该版本",
                    }
                    write_state(state)
                else:
                    await self._install_runtime(target)
                    self._operation_phase("switching")
                    state = read_state()
                    state["previous_version"] = current
                    state["active_version"] = target
                    state["last_update"] = {
                        "status": "ok",
                        "kind": "update",
                        "version": target,
                        "previous": current,
                        "at": iso_now(),
                        "error": None,
                    }
                    write_state(state)
                    await self._notify_switch(target)
            except Exception as exc:
                state = read_state()
                state["last_update"] = {
                    "status": "failed",
                    "kind": "update",
                    "version": target_version or "latest",
                    "previous": active_version(),
                    "at": iso_now(),
                    "error": str(exc)[:500],
                }
                write_state(state)
                if isinstance(exc, KernelError):
                    raise
                raise KernelError(f"更新失败：{exc}") from exc
            finally:
                self._operation = None
            return await self.status()

    async def start_update(self, target_version: str | None = None) -> dict[str, Any]:
        if self._update_task is not None and not self._update_task.done():
            raise KernelError("已有内核更新在进行中")
        if self._operation is not None:
            raise KernelError("已有内核操作在进行中")
        version = self._normalize_version(target_version) if target_version else None
        self._operation = {
            "kind": "update",
            "version": version or "latest",
            "phase": "queued",
            "started_at": iso_now(),
        }
        self._update_task = asyncio.create_task(self._run_update_job(version))
        return await self.status()

    async def _run_update_job(self, version: str | None) -> None:
        try:
            await self.update(version, preclaimed=True)
        except asyncio.CancelledError:
            self._operation = None
            raise
        except Exception as exc:  # noqa: BLE001 状态里已有 last_update 失败原因
            config_logger.warning("dsh kernel update failed: %s", exc)

    async def rollback(self, target_version: str | None = None) -> dict[str, Any]:
        async with self._op_lock:
            if self._operation is not None:
                raise KernelError("已有内核操作在进行中")
            state = read_state()
            target_raw = target_version or state.get("previous_version")
            if not target_raw:
                raise KernelError("没有可回滚的上一版本")
            target = self._normalize_version(str(target_raw))
            if not version_installed(target):
                raise KernelError(f"版本 {target} 未安装，无法回滚")
            current = active_version()
            if target == current:
                return await self.status()
            self._operation = {
                "kind": "rollback",
                "version": target,
                "phase": "switching",
                "started_at": iso_now(),
            }
            try:
                await self._check_binary_version(target)
                state = read_state()
                state["active_version"] = target
                state["previous_version"] = current
                state["last_update"] = {
                    "status": "ok",
                    "kind": "rollback",
                    "version": target,
                    "previous": current,
                    "at": iso_now(),
                    "error": None,
                }
                write_state(state)
                await self._notify_switch(target)
                self._operation = None
                return await self.status()
            except Exception as exc:
                state = read_state()
                state["last_update"] = {
                    "status": "failed",
                    "kind": "rollback",
                    "version": target,
                    "previous": current,
                    "at": iso_now(),
                    "error": str(exc)[:500],
                }
                write_state(state)
                self._operation = None
                if isinstance(exc, KernelError):
                    raise
                raise KernelError(f"回滚失败：{exc}") from exc

    async def set_auto_update(self, enabled: bool) -> dict[str, Any]:
        state = read_state()
        state["auto_update"] = bool(enabled)
        write_state(state)
        if enabled:
            self.trigger_auto_update()
        return await self.status()

    def trigger_auto_update(self) -> None:
        if self._auto_task is not None and not self._auto_task.done():
            return
        self._auto_task = asyncio.create_task(self._auto_update_once())

    async def _auto_update_once(self) -> None:
        try:
            state = read_state()
            if not state.get("auto_update"):
                return
            try:
                state = await self.check_latest(force=True)
            except KernelError as exc:
                config_logger.warning("dsh kernel auto check failed: %s", exc)
                return
            latest = state.get("latest_version")
            if not latest:
                return
            active = active_version()
            if compare_versions(str(latest), active) <= 0:
                return
            if self._operation is not None or (
                self._update_task is not None and not self._update_task.done()
            ):
                return
            last_attempt = state.get("last_auto_attempt") or {}
            if last_attempt.get("version") == latest and last_attempt.get("error"):
                attempted = _parse_iso(last_attempt.get("at"))
                if attempted is not None and time.time() - attempted < AUTO_UPDATE_RETRY_SECONDS:
                    return
            try:
                await self.update(str(latest))
                state = read_state()
                state["last_auto_attempt"] = {"version": latest, "at": iso_now(), "error": None}
                write_state(state)
            except Exception as exc:  # noqa: BLE001 自动更新失败记录后退避
                state = read_state()
                state["last_auto_attempt"] = {
                    "version": latest,
                    "at": iso_now(),
                    "error": str(exc)[:500],
                }
                write_state(state)
                config_logger.warning("dsh kernel auto update to %s failed: %s", latest, exc)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 后台任务不能把应用带崩
            config_logger.warning("dsh kernel auto update error: %s", exc)

    async def auto_update_loop(self) -> None:
        try:
            initial = float(os.environ.get("AMETRINE_KERNEL_AUTO_UPDATE_INITIAL_DELAY_SECONDS", "45"))
            await asyncio.sleep(max(0.0, initial))
            while True:
                try:
                    if read_state().get("auto_update"):
                        await self._auto_update_once()
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    config_logger.warning("dsh kernel auto update loop error: %s", exc)
                interval = float(
                    os.environ.get("AMETRINE_KERNEL_AUTO_UPDATE_INTERVAL_SECONDS", "21600")
                )
                await asyncio.sleep(max(1.0, interval))
        except asyncio.CancelledError:
            return


_kernel: KernelService | None = None


def get_kernel() -> KernelService:
    global _kernel
    if _kernel is None:
        _kernel = KernelService()
    return _kernel


def reset_kernel_for_tests() -> None:
    global _kernel
    _kernel = None
