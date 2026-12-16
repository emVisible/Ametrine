"""dsh profile 控制桥：从 Ametrine 后端调用 out-of-tree bundle 暴露的 pluginManager / pluginMarket。

每次控制调用不是直接读 dsh 安装目录，而是启动一个真实 dsh runtime（目标 profile +
控制 overlay），由 bundle 里的 `ametrine-control` 插件在 127.0.0.1 上开一个临时端口。
这样插件管理走的是 dsh 自己的服务与校验，Ametrine 不复制一套安装逻辑。
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import os
import secrets
import shutil
import socket
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from uuid import UUID, uuid4

import httpx
from fastapi import HTTPException
from sqlalchemy import select

from src.activity import service as activity
from src.client import async_session
from src.middleware.logger import config_logger
from src.models import (PluginAudit, ProfileSnapshot, User)

from . import lock
from .dsh import EngineSupervisor, get_supervisor, sanitized_env
from .service import reason_of

PROFILE_FILES = (
    "package.json",
    "pnpm-lock.yaml",
    "cordis.patch.yml",
    "compatibility.json",
    "pnpm-workspace.yaml",
)

ALLOWED_METHODS = {
    "pluginManager.listPlugins",
    "pluginManager.listBundles",
    "pluginManager.readBundleDetail",
    "pluginManager.listVersionExemptions",
    "pluginManager.setVersionExemption",
    "pluginManager.setPluginEnabled",
    "pluginManager.setBundleEnabled",
    "pluginManager.installBundle",
    "pluginManager.removeBundle",
    "pluginManager.updateBundle",
    "pluginManager.listVersions",
    "pluginManager.waitForInstall",
    "pluginManager.cancelInstall",
    "pluginMarket.listIndexes",
    "pluginMarket.search",
    "pluginMarket.entry",
    "pluginMarket.readEntryDetail",
}


def profile_name(key: str) -> str:
    if key == "active":
        return lock.profile_active()
    if key == "dev":
        return lock.profile_dev()
    raise HTTPException(status_code=422, detail="profile 只能是 active 或 dev")


class ControlRuntime:
    def __init__(self, supervisor: EngineSupervisor) -> None:
        self.supervisor = supervisor
        self.proc: asyncio.subprocess.Process | None = None
        self.token = ""
        self.port = 0
        self.key = ""
        self._lock = asyncio.Lock()
        self.stderr_tail: list[str] = []

    @property
    def info_path(self) -> Path:
        return lock.runtimes_root() / f"control-{self.key}" / "control.json"

    async def _start_locked(self, key: str) -> None:
        await self.supervisor.ensure_profiles()
        self.key = key
        profile = profile_name(key)
        base = lock.runtimes_root() / f"control-{key}"
        workspace = base / "workspace"
        workspace.mkdir(parents=True, exist_ok=True)
        info = self.info_path
        info.unlink(missing_ok=True)
        self.token = secrets.token_urlsafe(32)
        self.port = 0
        env = sanitized_env()
        env["DSH_HOME"] = str(lock.home())
        env["AMETRINE_CONTROL_INFO"] = str(info)
        env["AMETRINE_CONTROL_TOKEN"] = self.token
        env["AMETRINE_CONTROL_LABEL"] = key
        overlay = self.supervisor.control_overlay(key)
        self.proc = await asyncio.create_subprocess_exec(
            str(lock.runtime_bin()),
            "--profile",
            profile,
            "--patch",
            str(overlay),
            cwd=str(workspace),
            env=env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        asyncio.create_task(self._drain())
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline:
            if self.proc.returncode is not None:
                raise RuntimeError(
                    f"控制 runtime 启动失败：{self.proc.returncode} {' | '.join(self.stderr_tail[-4:])}"
                )
            if info.exists():
                try:
                    data = json.loads(info.read_text(encoding="utf-8"))
                    if data.get("port"):
                        self.port = int(data["port"])
                        return
                except Exception:  # noqa: BLE001
                    pass
            await asyncio.sleep(0.2)
        raise RuntimeError("控制 runtime 没有在 40s 内报告控制端口")

    async def _drain(self) -> None:
        assert self.proc is not None and self.proc.stderr is not None
        try:
            while True:
                line = await self.proc.stderr.readline()
                if not line:
                    return
                text = line.decode("utf-8", "replace").rstrip()
                if text:
                    self.stderr_tail.append(text)
                    if len(self.stderr_tail) > 40:
                        self.stderr_tail.pop(0)
        except asyncio.CancelledError:
            pass

    async def ensure(self, key: str) -> None:
        async with self._lock:
            if (
                self.proc is not None
                and self.proc.returncode is None
                and self.port
                and self.key == key
            ):
                return
            await self.stop()
            await self._start_locked(key)

    async def stop(self) -> None:
        proc = self.proc
        self.proc = None
        self.port = 0
        if proc is not None and proc.returncode is None:
            try:
                proc.terminate()
                await asyncio.wait_for(proc.wait(), timeout=8)
            except Exception:  # noqa: BLE001
                try:
                    proc.kill()
                    await proc.wait()
                except Exception:  # noqa: BLE001
                    pass

    async def call(self, key: str, method: str, args: list, *, timeout: float = 120.0) -> Any:
        if method not in ALLOWED_METHODS:
            raise HTTPException(status_code=400, detail=f"不允许的控制方法：{method}")
        last_error: Exception | None = None
        for attempt in (1, 2):
            await self.ensure(key)
            try:
                async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
                    response = await client.post(
                        f"http://127.0.0.1:{self.port}/call",
                        headers={"Authorization": f"Bearer {self.token}"},
                        json={"method": method, "args": args},
                    )
                if response.status_code == 401:
                    raise RuntimeError("控制桥 token 被拒绝")
                try:
                    data = response.json()
                except Exception as exc:  # noqa: BLE001
                    raise RuntimeError(f"控制桥返回非 JSON（HTTP {response.status_code}）") from exc
                if not data.get("ok"):
                    err = data.get("error") or {}
                    raise ControlError(
                        str(err.get("message") or "控制调用失败"),
                        code=err.get("code"),
                        detail=err.get("detail"),
                    )
                return data.get("result")
            except ControlError:
                raise
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                config_logger.warning("control call %s failed (attempt %s): %s", method, attempt, exc)
                await self.stop()
                await asyncio.sleep(0.5)
        raise RuntimeError(f"控制桥调用失败：{last_error}")


class ControlError(Exception):
    def __init__(self, message: str, *, code: str | None = None, detail: Any = None):
        super().__init__(message)
        self.code = code
        self.detail = detail


_control: ControlRuntime | None = None


def get_control(supervisor: EngineSupervisor | None = None) -> ControlRuntime:
    global _control
    if _control is None:
        _control = ControlRuntime(supervisor or get_supervisor())
    return _control


# ── 快照与回滚 ──────────────────────────────────────────────────────────


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


async def snapshot_profile(
    key: str, user: User, *, label: str = "", stop_control: bool = True
) -> dict:
    profile = profile_name(key)
    pdir = lock.profile_dir(profile)
    if not pdir.exists():
        raise HTTPException(status_code=409, detail="profile 尚未初始化，先启动一次构建")
    if stop_control:
        await get_control().stop()
    snapshot_id = uuid4()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    target = lock.snapshots_root() / profile / f"{stamp}-{str(snapshot_id)[:8]}"
    target.mkdir(parents=True, exist_ok=True)
    files: dict[str, Any] = {}
    for name in PROFILE_FILES:
        src = pdir / name
        if src.exists():
            shutil.copy2(src, target / name)
            files[name] = {"sha256": _hash_file(src), "size": src.stat().st_size}
        else:
            files[name] = {"missing": True}
    (target / "manifest.json").write_text(
        json.dumps({"profile": profile, "files": files, "label": label}, indent=2),
        encoding="utf-8",
    )
    async with async_session() as db:
        row = ProfileSnapshot(
            id=snapshot_id,
            profile=profile,
            label=label[:120],
            path=str(target),
            files=files,
            created_by=user.id,
            meta={"key": key},
        )
        db.add(row)
        await db.commit()
    await activity.record(
        user=user,
        kind="plugin",
        summary=f"保存 profile 快照：{profile}",
        ref_id=str(snapshot_id),
        payload={"action": "snapshot", "profile": profile, "label": label},
    )
    return {
        "id": str(snapshot_id),
        "profile": profile,
        "label": label,
        "path": str(target),
        "files": files,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }


async def list_snapshots(profile: str | None = None) -> list[dict]:
    async with async_session() as db:
        query = select(ProfileSnapshot).order_by(ProfileSnapshot.created_at.desc()).limit(50)
        if profile:
            query = query.where(ProfileSnapshot.profile == profile)
        rows = (await db.execute(query)).scalars().all()
        return [
            {
                "id": str(row.id),
                "profile": row.profile,
                "label": row.label,
                "path": row.path,
                "files": row.files,
                "created_at": row.created_at.isoformat() if row.created_at else None,
            }
            for row in rows
        ]


def verify_snapshot_files(path: Path, files: dict[str, Any]) -> None:
    snap_root = lock.snapshots_root().resolve()
    try:
        resolved_path = path.resolve()
        resolved_path.relative_to(snap_root)
    except (OSError, ValueError):
        raise HTTPException(status_code=409, detail="快照路径不在快照目录内")
    for name in PROFILE_FILES:
        meta = files.get(name) or {}
        if meta.get("missing"):
            continue
        expected = meta.get("sha256")
        src = path / name
        if not expected or not src.exists():
            raise HTTPException(status_code=409, detail=f"快照文件缺失或不完整：{name}")
        if _hash_file(src) != expected:
            raise HTTPException(
                status_code=409, detail=f"快照文件校验失败（sha256 不符）：{name}"
            )


async def rollback_profile(
    snapshot_id: str, user: User, *, supervisor: EngineSupervisor | None = None
) -> dict:
    try:
        parsed = UUID(snapshot_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="快照不存在")
    async with async_session() as db:
        row = await db.get(ProfileSnapshot, parsed)
        if row is None:
            raise HTTPException(status_code=404, detail="快照不存在")
        profile = row.profile
        path = Path(row.path)
        files = row.files or {}
        key = (row.meta or {}).get("key") or (
            "dev" if profile == lock.profile_dev() else "active"
        )
    if not path.exists():
        raise HTTPException(status_code=409, detail="快照文件已被清理，无法回滚")
    verify_snapshot_files(path, files)
    await get_control().stop()
    sup = supervisor or get_supervisor()
    await sup.stop_profile_sessions(profile)
    pdir = lock.profile_dir(profile)
    for name in PROFILE_FILES:
        src = path / name
        dest = pdir / name
        if src.exists():
            shutil.copy2(src, dest)
        elif files.get(name, {}).get("missing"):
            dest.unlink(missing_ok=True)
    install_note = ""
    try:
        proc = await asyncio.create_subprocess_exec(
            "pnpm",
            "install",
            "--frozen-lockfile",
            cwd=str(pdir),
            env={**sanitized_env(), "CI": "1"},
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        out, err = await asyncio.wait_for(proc.communicate(), timeout=180)
        if proc.returncode != 0:
            install_note = (err or out).decode("utf-8", "replace")[-400:]
    except Exception as exc:  # noqa: BLE001
        install_note = f"pnpm install 未完成：{exc}"
    async with async_session() as db:
        db.add(
            PluginAudit(
                tenant_id=user.tenant_id,
                user_id=user.id,
                profile=profile,
                action="rollback",
                target=str(parsed),
                status="ok" if not install_note else "warning",
                detail={"snapshot": str(parsed), "pnpm": install_note[:2000], "confirm": True},
            )
        )
        await db.commit()
    await activity.record(
        user=user,
        kind="plugin",
        summary=f"回滚 profile：{profile}",
        ref_id=str(parsed),
        payload={"action": "rollback", "profile": profile, "pnpm": bool(install_note)},
    )
    return {
        "ok": True,
        "snapshot": str(parsed),
        "profile": profile,
        "pnpm_install": install_note,
    }


def read_market_indexes() -> list[str]:
    try:
        data = json.loads(lock.market_file().read_text(encoding="utf-8"))
        return [str(x) for x in (data.get("indexes") or []) if isinstance(x, str)]
    except Exception:  # noqa: BLE001
        return []


_BLOCKED_HOSTNAMES = {
    "localhost",
    "localhost.localdomain",
    "ip6-localhost",
    "metadata",
    "metadata.google.internal",
}


def _is_private_ip(value: str) -> bool:
    try:
        ip = ipaddress.ip_address(value)
    except ValueError:
        return False
    return bool(
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def validate_market_url(url: str) -> str:
    """市场索引 URL 校验：协议白名单 + 拒绝私网/回环/链路本地地址。"""
    if not isinstance(url, str) or not url or url != url.strip() or " " in url:
        raise HTTPException(status_code=422, detail=f"索引地址不合法：{url}")
    candidate = url[4:] if url.startswith("git+") else url
    if not (candidate.startswith("http://") or candidate.startswith("https://")):
        raise HTTPException(status_code=422, detail=f"索引地址不合法：{url}")
    parsed = urlparse(candidate)
    host = (parsed.hostname or "").strip("[]").lower().rstrip(".")
    if not host:
        raise HTTPException(status_code=422, detail=f"索引地址缺少主机名：{url}")
    if (
        host in _BLOCKED_HOSTNAMES
        or host.endswith(".localhost")
        or host.endswith(".local")
        or host.endswith(".internal")
        or _is_private_ip(host)
    ):
        raise HTTPException(status_code=422, detail=f"索引地址不能指向私网或本机：{url}")
    if not _is_private_ip(host):
        try:
            infos = socket.getaddrinfo(host, None)
        except OSError:
            infos = []
        for info in infos:
            address = str(info[4][0])
            if _is_private_ip(address):
                raise HTTPException(
                    status_code=422, detail=f"索引地址解析到私网或本机地址：{url}"
                )
    return url


async def set_market_indexes(urls: list[str], user: User) -> list[str]:
    for url in urls:
        validate_market_url(url)
    if len(set(urls)) != len(urls):
        raise HTTPException(status_code=422, detail="索引地址不能重复")
    lock.market_file().write_text(
        json.dumps({"indexes": urls}, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    await get_control().stop()
    async with async_session() as db:
        db.add(
            PluginAudit(
                tenant_id=user.tenant_id,
                user_id=user.id,
                profile="dev",
                action="market_indexes",
                target=",".join(urls)[:255],
                status="ok",
                detail={"indexes": urls, "confirm": True},
            )
        )
        await db.commit()
    return urls


async def audit_plugin_action(
    user: User,
    *,
    profile: str,
    action: str,
    target: str,
    status: str,
    detail: dict,
) -> None:
    async with async_session() as db:
        db.add(
            PluginAudit(
                tenant_id=user.tenant_id,
                user_id=user.id,
                profile=profile,
                action=action,
                target=target[:255],
                status=status,
                detail=detail,
            )
        )
        await db.commit()
    await activity.record(
        user=user,
        kind="plugin",
        summary=f"插件操作：{action} {target}",
        payload={"action": action, "profile": profile, "status": status, **detail},
    )
