"""Build 权限：只保留 dsh 原生 permission preset 这一种事实源。

dsh 自己拥有 sandbox-policy（read-only / workspace-write / danger-full-access）与
approval-policy（ask / never）；Ametrine 只记录用户选择的 preset 名称。网络与宿主
Git/SSH 凭据由运行 dsh 的本机进程原生继承，不再单独建模 allowlist 或凭据 broker。

旧版项目/会话 JSON 里的 network/extra_read_roots/git/write/host_access 在读取时
兼容迁移为对应的原生 preset，写回时只保留 `permission`。
"""

from __future__ import annotations

import re
from copy import deepcopy
from typing import Any, Iterable

PERMISSION_MODES = ("read-only", "workspace-write", "danger-full-access")
DEFAULT_PERMISSION = "workspace-write"
DEFAULT_CAPABILITIES: dict[str, Any] = {"permission": DEFAULT_PERMISSION}
_LEGACY_KEYS = {"network", "extra_read_roots", "git", "write", "host_access"}
_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$")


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


def _from_legacy(raw: dict[str, Any]) -> str:
    if raw.get("host_access") is True:
        return "danger-full-access"
    if raw.get("write") is False:
        return "read-only"
    return "workspace-write"


def normalize_capabilities(
    raw: Any,
    *,
    base: dict[str, Any] | None = None,
    allowed_project_roots: Iterable[str] | None = None,
    partial: bool = False,
    validate_paths: bool = True,
) -> dict[str, Any]:
    """归一化权限；`allowed_project_roots`/`validate_paths` 保留兼容调用签名。"""
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ValueError("capabilities 必须是对象")
    unknown = set(raw) - {"permission"} - _LEGACY_KEYS
    if unknown:
        raise ValueError(f"未知能力项：{', '.join(sorted(unknown))}")
    out = deepcopy(base) if base is not None else ({} if partial else default_capabilities())
    if "permission" in raw:
        permission = raw["permission"]
        if not isinstance(permission, str) or permission not in PERMISSION_MODES:
            raise ValueError(
                "capabilities.permission 只能是 read-only、workspace-write 或 danger-full-access"
            )
        out["permission"] = permission
        return out
    for legacy_bool in ("host_access", "write"):
        if legacy_bool in raw and not isinstance(raw[legacy_bool], bool):
            raise ValueError(f"capabilities.{legacy_bool} 必须是布尔值")
    # 旧 JSON：只有写/host 字段能映射成 permission；网络/额外目录/git 字段直接退役。
    if any(key in raw for key in ("host_access", "write")):
        out["permission"] = _from_legacy(raw)
    if not partial:
        out.setdefault("permission", DEFAULT_PERMISSION)
    return out


def effective_capabilities(
    project_caps: Any,
    session_caps: Any = None,
    *,
    allowed_project_roots: Iterable[str] | None = None,
) -> dict[str, Any]:
    project = normalize_capabilities(project_caps)
    if not session_caps:
        return project
    override = normalize_capabilities(session_caps, base=project, partial=True)
    return override
