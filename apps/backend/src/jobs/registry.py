"""进程内 worker 注册表：统一启动、心跳、最近错误与带超时的优雅停机关闭。"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

from src.middleware.logger import config_logger


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


@dataclass
class WorkerState:
    name: str
    factory: Callable[[], Awaitable[Any]]
    kind: str = "loop"
    status: str = "registered"
    started_at: datetime | None = None
    last_heartbeat: datetime | None = None
    last_error: str | None = None
    task: asyncio.Task[Any] | None = field(default=None, repr=False)
    ticker: asyncio.Task[Any] | None = field(default=None, repr=False)

    def snapshot(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "kind": self.kind,
            "status": self.status,
            "alive": bool(self.task is not None and not self.task.done()),
            "started_at": _iso(self.started_at),
            "last_heartbeat": _iso(self.last_heartbeat),
            "last_error": self.last_error,
        }


class WorkerRegistry:
    def __init__(self, *, heartbeat_interval: float = 1.0) -> None:
        self._heartbeat_interval = max(0.05, float(heartbeat_interval))
        self._workers: dict[str, WorkerState] = {}
        self._started = False

    def register(
        self,
        name: str,
        factory: Callable[[], Awaitable[Any]],
        *,
        kind: str = "loop",
    ) -> None:
        if name in self._workers:
            raise ValueError(f"worker 已注册：{name}")
        self._workers[name] = WorkerState(name=name, factory=factory, kind=kind)

    async def _tick(self, state: WorkerState) -> None:
        try:
            while True:
                await asyncio.sleep(self._heartbeat_interval)
                if state.status == "running":
                    state.last_heartbeat = _now()
        except asyncio.CancelledError:
            return

    async def _run(self, state: WorkerState) -> None:
        state.status = "running"
        state.started_at = _now()
        state.last_heartbeat = state.started_at
        if state.kind == "loop":
            state.ticker = asyncio.create_task(self._tick(state))
        try:
            await state.factory()
            if state.status == "running":
                state.status = "finished"
        except asyncio.CancelledError:
            state.status = "stopped"
            raise
        except Exception as exc:  # noqa: BLE001 单 worker 失败不拖垮其它任务
            state.status = "failed"
            state.last_error = f"{type(exc).__name__}: {exc}"[:500]
            config_logger.warning("worker %s failed: %s", state.name, state.last_error)
        finally:
            if state.ticker is not None and not state.ticker.done():
                state.ticker.cancel()

    async def start_all(self) -> None:
        if self._started:
            return
        self._started = True
        for state in self._workers.values():
            state.task = asyncio.create_task(self._run(state), name=f"worker:{state.name}")

    async def stop_all(self, *, timeout: float = 5.0) -> list[str]:
        """取消所有 worker 并等待退出（带超时）；返回被停止 worker 名。"""
        self._started = False
        stopped: list[str] = []
        tasks: list[asyncio.Task[Any]] = []
        for state in self._workers.values():
            if state.ticker is not None and not state.ticker.done():
                state.ticker.cancel()
                tasks.append(state.ticker)
            if state.task is not None and not state.task.done():
                state.task.cancel()
                tasks.append(state.task)
                stopped.append(state.name)
            elif state.task is not None and state.status == "running":
                state.status = "stopped"
        if tasks:
            try:
                await asyncio.wait_for(
                    asyncio.gather(*tasks, return_exceptions=True), timeout=timeout
                )
            except asyncio.TimeoutError:
                for task in tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
        for state in self._workers.values():
            if state.task is not None and state.status in ("running", "registered"):
                state.status = "stopped"
            # 允许同一 registry 再次启动（测试/重启）
            state.ticker = None
            if state.task is not None and state.task.done():
                state.task = None
        return stopped

    def snapshot(self) -> list[dict[str, Any]]:
        return [state.snapshot() for state in self._workers.values()]

    def get(self, name: str) -> WorkerState | None:
        return self._workers.get(name)


_registry: WorkerRegistry | None = None


def set_worker_registry(registry: WorkerRegistry | None) -> None:
    global _registry
    _registry = registry


def get_worker_registry() -> WorkerRegistry:
    global _registry
    if _registry is None:
        _registry = WorkerRegistry()
    return _registry
