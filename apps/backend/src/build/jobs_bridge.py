"""Build 后台任务控制桥：后端 → session 内 out-of-tree `ametrine-jobs` 插件的命令队列。

dsh 的 job 生命周期事件（job/registered、job/settled）已经经 session.event 落到
build_event；这里只负责把“结束后台 job”这样的控制命令送进运行中的 runtime。
不用新的入站端口：插件在沙箱内通过允许的网关端口长轮询本端点，保持网络边界不变。
"""

from __future__ import annotations

import asyncio
from typing import Any


class JobsBridge:
    def __init__(self) -> None:
        self._queues: dict[str, asyncio.Queue[dict[str, Any]]] = {}
        self._active: dict[str, int] = {}

    def _queue(self, session_id: str) -> asyncio.Queue[dict[str, Any]]:
        key = str(session_id)
        queue = self._queues.get(key)
        if queue is None:
            queue = asyncio.Queue()
            self._queues[key] = queue
        return queue

    async def enqueue(self, session_id: str, command: dict[str, Any]) -> None:
        await self._queue(str(session_id)).put(dict(command))

    async def wait_command(
        self, session_id: str, *, timeout: float = 20.0
    ) -> dict[str, Any] | None:
        key = str(session_id)
        queue = self._queue(key)
        self._active[key] = self._active.get(key, 0) + 1
        try:
            return await asyncio.wait_for(queue.get(), timeout=timeout)
        except asyncio.TimeoutError:
            return None
        finally:
            self._active[key] = max(0, self._active.get(key, 1) - 1)

    def clear(self, session_id: str) -> None:
        key = str(session_id)
        self._queues.pop(key, None)

    def pending(self, session_id: str) -> int:
        queue = self._queues.get(str(session_id))
        return queue.qsize() if queue is not None else 0


_bridge = JobsBridge()


def get_jobs_bridge() -> JobsBridge:
    return _bridge
