"""Build 项目/会话能力结构与校验。

能力是外层沙箱与网络/凭据边界的唯一输入源：默认全部关闭（仅项目根可写是 Build
既有行为），任何放宽都必须经确认接口写入审计并重启对应 runtime。
"""

from __future__ import annotations

import re
from copy import deepcopy
from typing import Any, Iterable

DEFAULT_CAPABILITIES: dict[str, Any] = {
    "network": {"mode": "off", "hosts": []},
    "extra_read_roots": [],
    "git": {"enabled": False, "provider": "github", "scopes": []},
    "write": True,
}

_HOST_RE = re.compile(
    r"^(?:\*\.)?[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*\.?$"
)
_IPV4_RE = re.compile(r"^\d{1,3}(?:\.\d{1,3}){3}$")
_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$")
_SCOPE_RE = re.compile(r"^[A-Za-z0-9:_./-]{1,64}$")


def default_capabilities() -> dict[str, Any]:
    return deepcopy(DEFAULT_CAPABILITIES)


def normalize_slug(raw: str | None, *, fallback: str = "project") -> str:
    text = (raw or "").strip()
    if not text:
        text = fallback
    text = re.sub(r"[^A-Za-z0-9._-]+", "-", text).strip("-._")
    if not text or text in (".", ".."):
        text = fallback
    if len(text) > 63:
        text = text[:63].rstrip("-._") or fallback
    if not _SLUG_RE.match(text):
        text = fallback
    return text


def _normalize_host(raw: Any) -> str:
    if not isinstance(raw, str):
        raise ValueError("network.hosts 里的每一项必须是字符串")
    text = raw.strip().lower()
    if not text or len(text) > 260:
        raise ValueError(f"network.hosts 条目不合法：{raw!r}")
    if "://" in text or "/" in text or " " in text or "@" in text or "\\" in text:
        raise ValueError(f"network.hosts 只接受主机名（可带 :端口），不接受 URL 或路径：{raw!r}")
    host = text
    port: str | None = None
    if text.count(":") == 1:
        host, port = text.split(":", 1)
    elif text.count(":") > 1:
        raise ValueError(f"network.hosts 条目不合法：{raw!r}")
    if port is not None:
        if not port.isdigit():
            raise ValueError(f"network.hosts 端口不合法：{raw!r}")
        port_num = int(port)
        if not (1 <= port_num <= 65535):
            raise ValueError(f"network.hosts 端口超出范围：{raw!r}")
        port = str(port_num)
    if not host or len(host) > 253:
        raise ValueError(f"network.hosts 主机名不合法：{raw!r}")
    if not (_HOST_RE.match(host) or _IPV4_RE.match(host)):
        raise ValueError(f"network.hosts 主机名不合法：{raw!r}")
    if _IPV4_RE.match(host):
        octets = [int(part) for part in host.split(".")]
        if any(o < 0 or o > 255 for o in octets):
            raise ValueError(f"network.hosts 地址不合法：{raw!r}")
    return f"{host}:{port}" if port else host


def _validate_extra_root(
    value: Any,
    allowed_roots: Iterable[str] | None,
    *,
    validate_paths: bool = True,
) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("extra_read_roots 里的每一项必须是非空绝对路径")
    from pathlib import Path

    from . import lock  # noqa: PLC0415

    candidate = Path(value).expanduser()
    if not candidate.is_absolute():
        raise ValueError(f"extra_read_roots 必须是绝对路径：{value}")
    resolved = candidate.resolve(strict=False)
    if allowed_roots is not None:
        roots = [Path(p).expanduser().resolve() for p in allowed_roots]
        if not any(resolved != root and resolved.is_relative_to(root) for root in roots):
            raise ValueError(
                f"extra_read_roots 不在允许的项目根白名单内：{value}（{lock.describe_project_roots()}）"
            )
    if validate_paths and (not resolved.exists() or not resolved.is_dir()):
        raise ValueError(f"extra_read_roots 目录不存在：{value}")
    return str(resolved)


def normalize_capabilities(
    raw: Any,
    *,
    base: dict[str, Any] | None = None,
    allowed_project_roots: Iterable[str] | None = None,
    partial: bool = False,
    validate_paths: bool = True,
) -> dict[str, Any]:
    """把能力输入归一成完整（或会话覆盖用的 partial）结构。

    `partial=True` 时只保留输入里出现的键，方便会话级覆盖；未出现的键不注入默认值，
    否则会话会把项目级设置悄悄重置成默认。
    """
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ValueError("capabilities 必须是对象")
    unknown = set(raw) - set(DEFAULT_CAPABILITIES)
    if unknown:
        raise ValueError(f"未知能力项：{', '.join(sorted(unknown))}")
    base_dict = deepcopy(base) if base is not None else (
        {} if partial else default_capabilities()
    )
    out: dict[str, Any] = deepcopy(base_dict)

    if "write" in raw:
        if not isinstance(raw["write"], bool):
            raise ValueError("capabilities.write 必须是布尔值")
        out["write"] = raw["write"]
    elif not partial:
        out.setdefault("write", True)

    if "network" in raw:
        net = raw["network"]
        if not isinstance(net, dict):
            raise ValueError("capabilities.network 必须是对象")
        existing = dict(out.get("network") or {"mode": "off", "hosts": []})
        unknown_net = set(net) - {"mode", "hosts"}
        if unknown_net:
            raise ValueError(f"未知网络能力项：{', '.join(sorted(unknown_net))}")
        if "mode" in net:
            mode = net["mode"]
            if mode not in ("off", "allowlist", "full"):
                raise ValueError("network.mode 只能是 off、allowlist 或 full")
            existing["mode"] = mode
        if "hosts" in net:
            hosts_raw = net["hosts"]
            if not isinstance(hosts_raw, list):
                raise ValueError("network.hosts 必须是数组")
            seen: list[str] = []
            for item in hosts_raw:
                host = _normalize_host(item)
                if host not in seen:
                    seen.append(host)
            existing["hosts"] = seen
        existing.setdefault("mode", "off")
        existing.setdefault("hosts", [])
        out["network"] = existing
    elif not partial:
        out.setdefault("network", {"mode": "off", "hosts": []})

    if "extra_read_roots" in raw:
        roots_raw = raw["extra_read_roots"]
        if not isinstance(roots_raw, list):
            raise ValueError("extra_read_roots 必须是数组")
        values: list[str] = []
        for item in roots_raw:
            root = _validate_extra_root(
                item, allowed_project_roots, validate_paths=validate_paths
            )
            if root not in values:
                values.append(root)
        out["extra_read_roots"] = values
    elif not partial:
        out.setdefault("extra_read_roots", [])

    if "git" in raw:
        git = raw["git"]
        if not isinstance(git, dict):
            raise ValueError("capabilities.git 必须是对象")
        existing_git = dict(out.get("git") or {"enabled": False, "provider": "github", "scopes": []})
        unknown_git = set(git) - {"enabled", "provider", "scopes"}
        if unknown_git:
            raise ValueError(f"未知 git 能力项：{', '.join(sorted(unknown_git))}")
        if "enabled" in git:
            if not isinstance(git["enabled"], bool):
                raise ValueError("git.enabled 必须是布尔值")
            existing_git["enabled"] = git["enabled"]
        if "provider" in git:
            provider = git["provider"]
            if provider not in ("github",):
                raise ValueError("git.provider 只支持 github")
            existing_git["provider"] = provider
        if "scopes" in git:
            scopes = git["scopes"]
            if not isinstance(scopes, list) or any(
                not isinstance(s, str) or not _SCOPE_RE.match(s.strip()) for s in scopes
            ):
                raise ValueError("git.scopes 必须是合法的 scope 字符串数组")
            existing_git["scopes"] = [s.strip() for s in scopes]
        existing_git.setdefault("enabled", False)
        existing_git.setdefault("provider", "github")
        existing_git.setdefault("scopes", [])
        out["git"] = existing_git
    elif not partial:
        out.setdefault("git", {"enabled": False, "provider": "github", "scopes": []})

    return out


def effective_capabilities(
    project_caps: Any,
    session_caps: Any = None,
    *,
    allowed_project_roots: Iterable[str] | None = None,
) -> dict[str, Any]:
    """项目默认 + 会话覆盖。会话覆盖只改它显式设置的项。"""
    project = normalize_capabilities(
        project_caps,
        allowed_project_roots=allowed_project_roots,
        validate_paths=False,
    )
    if not session_caps:
        return project
    return normalize_capabilities(
        session_caps,
        base=project,
        allowed_project_roots=allowed_project_roots,
        validate_paths=False,
    )
