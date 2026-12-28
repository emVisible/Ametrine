"""Git 凭据 broker 与 per-session credential helper。

PAT 用现有 AES-GCM（`inference/crypto.py`，PROVIDER_KEY_ENCRYPTION_KEY）加密存库；
明文只在该模块响应 broker 请求时短暂出现，绝不进入环境变量、磁盘文件或日志。
沙箱里的 git 通过 helper 用会话 grant token 调后端 `/api/build/git/credential`，
后端按当前项目/会话能力实时校验：必须开启 git capability 且请求域名在 network
allowlist 内，才把对应 host 的凭据交给 helper。
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.inference import crypto
from src.middleware.logger import config_logger
from src.models import (BuildGitCredential, BuildSession, BuildWorkspace,
                        PluginAudit, User)
from src.activity import service as activity

from . import capabilities, lock, proxy, root_policy, workspace_access

PROVIDER_GITHUB = "github"
PROVIDERS = (PROVIDER_GITHUB,)
HOST_RE = re.compile(
    r"^(?:\*\.)?[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*\.?$"
)


def aad_for(credential_id: int) -> bytes:
    return f"build-git:{int(credential_id)}".encode()


def normalize_host(raw: str) -> str:
    text = (raw or "").strip().lower().rstrip(".")
    if not text or len(text) > 255:
        raise HTTPException(status_code=422, detail="Git 凭据 host 不合法")
    if "://" in text or "/" in text or " " in text or "@" in text:
        raise HTTPException(status_code=422, detail="Git 凭据 host 只接受主机名（可带 :端口）")
    host = text
    port: str | None = None
    if text.count(":") == 1:
        host, port_text = text.split(":", 1)
        if not port_text.isdigit() or not (1 <= int(port_text) <= 65535):
            raise HTTPException(status_code=422, detail="Git 凭据 host 端口不合法")
        port = str(int(port_text))
    elif text.count(":") > 1:
        raise HTTPException(status_code=422, detail="Git 凭据 host 不合法")
    if not host or not HOST_RE.match(host):
        raise HTTPException(status_code=422, detail="Git 凭据 host 不合法")
    return f"{host}:{port}" if port else host


def _split_host_port(host: str) -> tuple[str, int | None]:
    text = (host or "").strip().lower().rstrip(".")
    if text.count(":") == 1:
        name, port_text = text.split(":", 1)
        if port_text.isdigit():
            return name, int(port_text)
    return text, None


def authorize_git_access(
    effective_caps: dict[str, Any],
    *,
    protocol: str,
    host: str,
) -> str:
    """校验当前能力是否允许为该 host 取凭据；返回规范化的 host 标识。"""
    proto = (protocol or "").strip().lower()
    if proto not in ("https", "http"):
        raise HTTPException(status_code=403, detail="Git 凭据只支持 http/https")
    normalized = normalize_host(host)
    git = effective_caps.get("git") or {}
    if not git.get("enabled") or git.get("provider", PROVIDER_GITHUB) != PROVIDER_GITHUB:
        raise HTTPException(status_code=403, detail="项目未开启 git 凭据能力")
    network = effective_caps.get("network") or {}
    mode = network.get("mode")
    if mode == "off" or mode not in ("allowlist", "full"):
        raise HTTPException(status_code=403, detail="项目未开启网络访问")
    if mode == "allowlist":
        entries = proxy.parse_allowlist(network.get("hosts") or [])
        hostname, explicit_port = _split_host_port(normalized)
        port = explicit_port if explicit_port is not None else (443 if proto == "https" else 80)
        if not proxy.host_matches(hostname, port, entries):
            raise HTTPException(status_code=403, detail=f"域名不在网络 allowlist 内：{hostname}")
    return normalized


def credential_to_dict(row: BuildGitCredential) -> dict[str, Any]:
    return {
        "id": int(row.id),
        "provider": row.provider,
        "host": row.host,
        "credential_hint": row.credential_hint or "",
        "has_token": row.credential_ciphertext is not None,
        "credential_key_version": int(row.credential_key_version or 1),
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


async def _audit(
    db: AsyncSession,
    user: User,
    *,
    action: str,
    target: str,
    status: str,
    detail: dict[str, Any],
) -> None:
    db.add(
        PluginAudit(
            tenant_id=user.tenant_id,
            user_id=user.id,
            profile="build-git",
            action=action,
            target=target[:255],
            status=status,
            detail=detail,
        )
    )


async def list_credentials(db: AsyncSession, user: User) -> list[dict[str, Any]]:
    rows = (
        await db.execute(
            select(BuildGitCredential)
            .where(BuildGitCredential.user_id == user.id)
            .order_by(BuildGitCredential.host.asc())
        )
    ).scalars().all()
    return [credential_to_dict(row) for row in rows]


async def set_credential(
    db: AsyncSession,
    user: User,
    *,
    provider: str = PROVIDER_GITHUB,
    host: str = "github.com",
    token: str,
) -> dict[str, Any]:
    provider = (provider or PROVIDER_GITHUB).strip().lower()
    if provider not in PROVIDERS:
        raise HTTPException(status_code=422, detail="目前只支持 github 凭据")
    host = normalize_host(host or "github.com")
    token = (token or "").strip()
    if not token:
        raise HTTPException(status_code=422, detail="Git 凭据 token 不能为空")
    if len(token) > 4096:
        raise HTTPException(status_code=422, detail="Git 凭据 token 过长")
    row = (
        await db.execute(
            select(BuildGitCredential).where(
                BuildGitCredential.user_id == user.id,
                BuildGitCredential.provider == provider,
                BuildGitCredential.host == host,
            )
        )
    ).scalar_one_or_none()
    rotated = row is not None
    if row is None:
        row = BuildGitCredential(
            user_id=user.id,
            tenant_id=user.tenant_id,
            provider=provider,
            host=host,
            created_by=user.id,
        )
        db.add(row)
        await db.flush()
    try:
        ciphertext, nonce = crypto.encrypt(token, aad=aad_for(row.id))
    except crypto.CryptoUnavailable as exc:
        await db.rollback()
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    row.credential_ciphertext = ciphertext
    row.credential_nonce = nonce
    row.credential_hint = crypto.hint(token)
    row.credential_key_version = (
        int(row.credential_key_version or 1) + 1 if rotated else 1
    )
    await _audit(
        db,
        user,
        action="git_credential_set",
        target=host,
        status="ok",
        detail={
            "provider": provider,
            "host": host,
            "hint": row.credential_hint,
            "rotated": rotated,
        },
    )
    await db.commit()
    await db.refresh(row)
    await activity.record(
        user=user,
        kind="build",
        summary=f"保存 Git 凭据：{host}",
        ref_id=str(row.id),
        payload={"action": "git_credential_set", "host": host, "provider": provider},
    )
    return credential_to_dict(row)


async def delete_credential(
    db: AsyncSession, user: User, credential_id: int
) -> dict[str, Any]:
    try:
        parsed = int(credential_id)
    except (TypeError, ValueError):
        raise HTTPException(status_code=404, detail="Git 凭据不存在")
    row = await db.get(BuildGitCredential, parsed)
    if row is None or row.user_id != user.id:
        raise HTTPException(status_code=404, detail="Git 凭据不存在")
    host = row.host
    await db.delete(row)
    await _audit(
        db,
        user,
        action="git_credential_deleted",
        target=host,
        status="ok",
        detail={"provider": row.provider, "host": host},
    )
    await db.commit()
    await activity.record(
        user=user,
        kind="build",
        summary=f"删除 Git 凭据：{host}",
        payload={"action": "git_credential_deleted", "host": host},
    )
    return {"id": parsed, "deleted": True}


async def _credential_row(
    db: AsyncSession, *, user_id: int, provider: str, host: str
) -> BuildGitCredential | None:
    return (
        await db.execute(
            select(BuildGitCredential).where(
                BuildGitCredential.user_id == user_id,
                BuildGitCredential.provider == provider,
                BuildGitCredential.host == host,
            )
        )
    ).scalar_one_or_none()


def decrypt_token(row: BuildGitCredential) -> str:
    if row.credential_ciphertext is None or row.credential_nonce is None:
        raise HTTPException(status_code=404, detail="该 host 还没有保存 Git 凭据")
    try:
        return crypto.decrypt(
            bytes(row.credential_ciphertext),
            bytes(row.credential_nonce),
            aad=aad_for(row.id),
        )
    except crypto.CryptoUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


async def broker_credential(
    db: AsyncSession,
    user: User,
    *,
    session_id: str,
    protocol: str,
    host: str,
    path: str = "",
) -> dict[str, Any]:
    """按会话能力实时校验并发放一张凭据；响应只回给 helper。"""
    from uuid import UUID  # noqa: PLC0415

    try:
        sid = UUID(str(session_id))
    except ValueError:
        raise HTTPException(status_code=403, detail="构建会话无效")
    session = await db.get(BuildSession, sid)
    if session is None or session.user_id != user.id:
        raise HTTPException(status_code=404, detail="构建会话不存在")
    row = await db.get(BuildWorkspace, session.workspace_id)
    if row is None or not await workspace_access.workspace_allowed(
        db, user, row, "write"
    ):
        raise HTTPException(status_code=404, detail="项目不存在")
    workspace = row
    try:
        allowed_roots = await root_policy.allowed_roots_for_db(db, user)
        if getattr(workspace, "user_id", user.id) != user.id:
            from types import SimpleNamespace  # noqa: PLC0415

            owner_ctx = SimpleNamespace(
                id=workspace.user_id,
                tenant_id=getattr(workspace, "tenant_id", None),
            )
            allowed_roots = list(
                dict.fromkeys(
                    [*allowed_roots, *await root_policy.allowed_roots_for_db(db, owner_ctx)]
                )
            )
        effective = capabilities.effective_capabilities(
            workspace.capabilities,
            (session.meta or {}).get("capabilities"),
            allowed_project_roots=[str(p) for p in allowed_roots],
        )
    except ValueError as exc:
        raise HTTPException(status_code=403, detail=f"项目能力配置无效：{exc}") from exc
    try:
        normalized_host = authorize_git_access(
            effective, protocol=protocol, host=host
        )
    except HTTPException as exc:
        await _audit(
            db,
            user,
            action="git_credential_denied",
            target=str(host or "")[:255],
            status="denied",
            detail={
                "session_id": str(session.id),
                "provider": PROVIDER_GITHUB,
                "host": str(host or ""),
                "protocol": str(protocol or ""),
                "reason": str(exc.detail)[:200],
            },
        )
        await db.commit()
        raise
    row = await _credential_row(
        db, user_id=user.id, provider=PROVIDER_GITHUB, host=normalized_host
    )
    if row is None:
        await _audit(
            db,
            user,
            action="git_credential_denied",
            target=normalized_host,
            status="denied",
            detail={
                "session_id": str(session.id),
                "provider": PROVIDER_GITHUB,
                "host": normalized_host,
                "protocol": protocol,
                "reason": "credential_missing",
            },
        )
        await db.commit()
        raise HTTPException(status_code=404, detail="该 host 还没有保存 Git 凭据")
    token = decrypt_token(row)
    await _audit(
        db,
        user,
        action="git_credential_used",
        target=normalized_host,
        status="ok",
        detail={
            "session_id": str(session.id),
            "provider": PROVIDER_GITHUB,
            "host": normalized_host,
            "protocol": protocol,
            "path": str(path or "")[:200],
        },
    )
    await db.commit()
    return {"username": "x-access-token", "password": token, "host": normalized_host}


HELPER_FILENAME = "git-credential-ametrine"

HELPER_SCRIPT = r'''#!/usr/bin/python3
"""Ametrine per-session git credential helper (no secrets stored here)."""
import json
import os
import sys
import urllib.request

def main():
    op = sys.argv[1] if len(sys.argv) > 1 else "get"
    if op != "get":
        return 0
    data = {}
    for line in sys.stdin:
        line = line.rstrip("\r\n")
        if not line:
            break
        if "=" in line:
            key, value = line.split("=", 1)
            data[key] = value
    broker = os.environ.get("AMETRINE_GIT_BROKER_URL", "")
    token = os.environ.get("AMETRINE_BUILD_TOKEN", "")
    if not broker or not token:
        return 0
    payload = json.dumps({
        "protocol": data.get("protocol", ""),
        "host": data.get("host", ""),
        "path": data.get("path", ""),
    }).encode("utf-8")
    req = urllib.request.Request(
        broker,
        data=payload,
        headers={
            "Authorization": "Bearer " + token,
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return 0
    username = str(body.get("username") or "x-access-token")
    password = str(body.get("password") or "")
    if not password:
        return 0
    sys.stdout.write("username=" + username + "\n")
    sys.stdout.write("password=" + password + "\n")
    return 0

if __name__ == "__main__":
    sys.exit(main())
'''


def helper_path(build_home: Path) -> Path:
    return Path(build_home) / "bin" / HELPER_FILENAME


def git_config_path(build_home: Path) -> Path:
    return Path(build_home) / "gitconfig"


def ensure_git_helper(build_home: Path) -> Path:
    """写出不含任何秘密的 helper 脚本与 git 全局配置，供沙箱内 git 调用。"""
    home = Path(build_home)
    home.mkdir(parents=True, exist_ok=True)
    target = helper_path(home)
    target.parent.mkdir(parents=True, exist_ok=True)
    text = HELPER_SCRIPT
    if not target.exists() or target.read_text(encoding="utf-8") != text:
        target.write_text(text, encoding="utf-8")
    os.chmod(target, 0o700)
    config = git_config_path(home)
    config_text = (
        "[credential]\n"
        "\thelper =\n"
        f"\thelper = {target}\n"
        "\tinteractive = false\n"
        "[url \"https://github.com/\"]\n"
        "\tinsteadOf = git@github.com:\n"
        "\tinsteadOf = ssh://git@github.com/\n"
    )
    if not config.exists() or config.read_text(encoding="utf-8") != config_text:
        config.write_text(config_text, encoding="utf-8")
    return target
