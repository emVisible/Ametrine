"""Build 的可选本机通知与审批/提问超时配置。

浏览器通知由前端 Notification API 负责；这里只提供 macOS `osascript` 的可选
本机通知（默认关闭，环境变量 AMETRINE_BUILD_LOCAL_NOTIFY=1 开启）。通知失败
只记日志，绝不能影响构建运行本身。
"""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys

from src.middleware.logger import config_logger

DEFAULT_INTERACTION_TIMEOUT_SECONDS = 1800.0


def interaction_timeout_seconds() -> float:
    raw = os.environ.get("AMETRINE_BUILD_INTERACTION_TIMEOUT_SECONDS")
    if raw is None:
        return DEFAULT_INTERACTION_TIMEOUT_SECONDS
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return DEFAULT_INTERACTION_TIMEOUT_SECONDS
    return value if value > 0 else DEFAULT_INTERACTION_TIMEOUT_SECONDS


def local_notify_enabled() -> bool:
    return (
        os.environ.get("AMETRINE_BUILD_LOCAL_NOTIFY") == "1"
        and sys.platform == "darwin"
        and shutil.which("osascript") is not None
    )


def _escape_applescript(text: str) -> str:
    return str(text).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")[:300]


def osascript_argv(title: str, body: str) -> list[str]:
    script = (
        f'display notification "{_escape_applescript(body)}" '
        f'with title "{_escape_applescript(title)}"'
    )
    return ["osascript", "-e", script]


def send_local_notification(
    title: str, body: str = "", *, timeout: float = 5.0
) -> bool:
    if not local_notify_enabled():
        return False
    try:
        result = subprocess.run(
            osascript_argv(title, body),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        if result.returncode != 0:
            config_logger.warning(
                "build local notification failed: %s", (result.stderr or "").strip()[:200]
            )
            return False
        return True
    except Exception as exc:  # noqa: BLE001
        config_logger.warning("build local notification failed: %s", exc)
        return False


async def notify_local(title: str, body: str = "") -> bool:
    if not local_notify_enabled():
        return False
    try:
        return await asyncio.to_thread(send_local_notification, title, body)
    except Exception as exc:  # noqa: BLE001
        config_logger.warning("build local notification failed: %s", exc)
        return False
