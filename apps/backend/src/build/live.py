"""Build 的瞬时流式文本。

只放内存：token 级增量是阅读体验，不是事实源。最终 assistant/message 会落
build_event；重启或页面刷新后以事件为准，不把半截文本写进数据库。
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional


@dataclass
class LiveState:
    run_id: Optional[str] = None
    text: str = ""
    reasoning: str = ""
    updated_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


_LIVE: dict[str, LiveState] = {}
_LOCK = threading.Lock()


def append(
    session_id: str,
    *,
    text: str = "",
    reasoning: str = "",
    run_id: str | None = None,
) -> None:
    if not text and not reasoning:
        return
    with _LOCK:
        state = _LIVE.setdefault(str(session_id), LiveState())
        if run_id:
            state.run_id = str(run_id)
        if text:
            state.text = (state.text + text)[-12000:]
        if reasoning:
            state.reasoning = (state.reasoning + reasoning)[-8000:]
        state.updated_at = datetime.now(timezone.utc)


def snapshot(session_id: str) -> dict:
    with _LOCK:
        state = _LIVE.get(str(session_id))
        if state is None:
            return {"text": "", "reasoning": "", "updated_at": None}
        return {
            "text": state.text,
            "reasoning": state.reasoning,
            "updated_at": state.updated_at.isoformat(),
        }


def clear(session_id: str) -> None:
    with _LOCK:
        _LIVE.pop(str(session_id), None)
