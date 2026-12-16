"""DSH 集成路径与锁文件。所有与版本相关的路径只有这一处来源。"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[4]
LOCK_PATH = ROOT / "config" / "dsh-lock.json"


def load_lock() -> dict[str, Any]:
    return json.loads(LOCK_PATH.read_text(encoding="utf-8"))


_LOCK = load_lock()


def home() -> Path:
    return Path(os.path.expanduser(_LOCK["home"]))


def runtime_dir(version: str | None = None) -> Path:
    version = version or _LOCK["version"]
    return Path(os.path.expanduser(_LOCK["runtime"]["root"])) / version


def runtime_bin() -> Path:
    return runtime_dir() / _LOCK["runtime"]["bin"]


def profile_active() -> str:
    return _LOCK["profiles"]["active"]


def profile_dev() -> str:
    return _LOCK["profiles"]["dev"]


def bundle_dir() -> Path:
    return ROOT / "apps" / "dsh-bundle"


def bundle_name() -> str:
    return _LOCK["bundle"]["name"]


def version() -> str:
    return _LOCK["version"]


def gateway_base() -> str:
    return os.environ.get(
        "AMETRINE_BUILD_GATEWAY_BASE", "http://127.0.0.1:3000/api/build/gateway/v1"
    ).rstrip("/")


def workspaces_root() -> Path:
    root = Path(
        os.path.expanduser(
            os.environ.get("AMETRINE_BUILD_WORKSPACES", "~/.ametrine/build/workspaces")
        )
    )
    root.mkdir(parents=True, exist_ok=True)
    return root


def build_home_root() -> Path:
    root = Path(
        os.path.expanduser(
            os.environ.get("AMETRINE_BUILD_HOME_ROOT", "~/.ametrine/build/home")
        )
    )
    root.mkdir(parents=True, exist_ok=True)
    return root


def user_build_home(user_id: int) -> Path:
    """每个用户的 build HOME：dsh 子进程的 HOME，不共享 ~/.ssh 或 git 凭据。"""
    path = build_home_root() / f"u{user_id}"
    path.mkdir(parents=True, exist_ok=True)
    return path


def user_tmp(user_id: int) -> Path:
    path = user_build_home(user_id) / "tmp"
    path.mkdir(parents=True, exist_ok=True)
    return path


def runtimes_root() -> Path:
    root = home() / "runtime"
    root.mkdir(parents=True, exist_ok=True)
    return root


def market_file() -> Path:
    path = home() / "market.json"
    if not path.exists():
        path.write_text('{"indexes": []}\n', encoding="utf-8")
    return path


def snapshots_root() -> Path:
    root = home() / "snapshots"
    root.mkdir(parents=True, exist_ok=True)
    return root


def profile_dir(profile: str) -> Path:
    return home() / "profiles" / profile
