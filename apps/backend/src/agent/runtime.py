"""AgentRuntime：统一 dsh 执行核的薄外观与事件归一化。

不实现第二套工具循环：start/respond/cancel 全部委托 EngineSupervisor；
事件投影把 BuildEvent/live token 归一化为 Amy/Build 共用的流事件。
"""

from __future__ import annotations

import asyncio
import re
import time
from typing import Any, AsyncIterator
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import or_, select

from src.build import live
from src.build.dsh import get_supervisor
from src.build.service import BuildService
from src.middleware.logger import config_logger
from src.models import BuildEvent, BuildRun, BuildSession, User

TERMINAL_RUN_STATUSES = {"done", "failed", "cancelled", "interrupted"}

_SECRET_PATTERNS = (
    re.compile(r"sk-[A-Za-z0-9_-]{12,}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._-]{12,}"),
    re.compile(r"(?i)(token|api[_-]?key|secret|password)\s*[=:]\s*\S+"),
)


def redact_text(text: Any, limit: int = 160) -> str:
    value = " ".join(str(text or "").split())
    for pattern in _SECRET_PATTERNS:
        value = pattern.sub("[REDACTED]", value)
    return value if len(value) <= limit else value[: limit - 1] + "…"


def _event_data(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {}
    data = payload.get("data")
    return data if isinstance(data, dict) else payload


def _assistant_text(data: dict[str, Any]) -> str:
    message = data.get("message")
    if isinstance(message, dict):
        parts = [
            str(block.get("text") or "")
            for block in (message.get("content") or [])
            if isinstance(block, dict) and block.get("type") == "text"
        ]
        text = "".join(parts)
        if text:
            return text
    return str(data.get("text") or "")


def _tool_summary(name: str, args: Any) -> str:
    if not isinstance(args, dict):
        return redact_text(args, 120)
    preferred = (
        "command",
        "path",
        "file_path",
        "pattern",
        "query",
        "url",
        "description",
        "prompt",
        "goal",
    )
    for key in preferred:
        if key in args and str(args.get(key) or "").strip():
            return redact_text(f"{name} {key}={args[key]}", 160)
    keys = ", ".join(sorted(str(k) for k in args.keys())[:8])
    return redact_text(f"{name}({keys})", 160)


def _approval_human_action(payload: dict[str, Any], kind: str) -> str:
    if kind == "approval":
        details = payload.get("details") if isinstance(payload.get("details"), dict) else {}
        summary = str(details.get("summary") or payload.get("toolName") or "操作需要审批")
        name = str(details.get("name") or payload.get("toolName") or "tool")
        return f"批准执行 {name}：{summary}"[:2000]
    questions = payload.get("questions") if isinstance(payload.get("questions"), list) else []
    first = questions[0] if questions and isinstance(questions[0], dict) else {}
    return str(first.get("question") or "模型有一个问题需要你回答")[:2000]


def normalize_event(
    event_type: str,
    data: dict[str, Any],
    *,
    seq: int | None = None,
    run_id: str | None = None,
    timestamp: str | None = None,
) -> dict[str, Any] | None:
    """把 BuildEvent 类型/数据转成统一流事件；未知类型返回 None。"""
    base = {"seq": seq, "run_id": run_id}
    if timestamp:
        base["created_at"] = timestamp
    if event_type == "tool/call":
        call_id = str(data.get("callId") or data.get("call_id") or "")
        name = str(data.get("name") or data.get("toolName") or "tool")
        raw_args = data.get("arguments")
        if isinstance(raw_args, str):
            raw_text = raw_args
            args_chars = len(raw_args)
            summary = redact_text(f"{name} {raw_args}", 160)
        else:
            raw_text = None
            args_chars = len(str(raw_args or ""))
            summary = _tool_summary(name, raw_args)
        return {
            "type": "tool_call",
            "call_id": call_id,
            "name": name,
            "summary": summary,
            "args_chars": args_chars,
            **base,
        }
    if event_type == "tool/result":
        call_id = str(data.get("callId") or data.get("call_id") or "")
        name = str(data.get("name") or data.get("toolName") or "tool")
        error = data.get("error") or data.get("isError") or data.get("status") == "error"
        result = data.get("result")
        if result is None:
            result = data.get("output") or data.get("text") or ""
        text = result if isinstance(result, str) else str(result or "")
        return {
            "type": "tool_result",
            "call_id": call_id,
            "name": name,
            "status": "error" if error else "ok",
            "summary": redact_text(text or ("执行失败" if error else "完成"), 160),
            "chars": len(text),
            **base,
        }
    if event_type == "interaction/request":
        kind = str(data.get("kind") or "approval")
        payload = data.get("payload") if isinstance(data.get("payload"), dict) else {}
        options = []
        if kind == "approval":
            options = [
                {"value": "allowed-once", "label": "允许一次"},
                {"value": "rejected", "label": "拒绝"},
            ]
        else:
            questions = payload.get("questions") if isinstance(payload.get("questions"), list) else []
            first = questions[0] if questions and isinstance(questions[0], dict) else {}
            raw_options = first.get("options") if isinstance(first.get("options"), list) else []
            options = raw_options[:20]
        return {
            "type": "interaction",
            "interaction_id": str(data.get("interaction_id") or ""),
            "kind": kind,
            "human_action": _approval_human_action(payload, kind),
            "options": options,
            "payload": payload,
            **base,
        }
    if event_type in ("interaction/answered", "interaction/timed_out", "interaction/cancelled"):
        status = {
            "interaction/answered": "answered",
            "interaction/timed_out": "timed_out",
            "interaction/cancelled": "cancelled",
        }[event_type]
        return {
            "type": "interaction_closed",
            "interaction_id": str(data.get("interaction_id") or ""),
            "kind": data.get("kind"),
            "status": status,
            **base,
        }
    if event_type == "assistant/message":
        event: dict[str, Any] = {
            "type": "message",
            "text": _assistant_text(data),
            **base,
        }
        if isinstance(data.get("usage"), dict):
            event["usage"] = data["usage"]
        for key in ("model", "provider"):
            if data.get(key):
                event[key] = data[key]
        return event
    if event_type == "ametrine/error":
        return {
            "type": "error",
            "message": redact_text(data.get("message") or "运行失败", 300),
            **base,
        }
    if event_type == "ametrine/cancelled":
        return {"type": "cancelled", **base}
    if event_type == "compaction/summary":
        return {"type": "compaction", **base}
    return None


class AgentRuntime:
    """共享执行核外观。supervisor/session_factory 可注入用于测试。"""

    def __init__(self, *, supervisor: Any | None = None, session_factory: Any | None = None):
        self._supervisor = supervisor
        self._session_factory = session_factory

    def supervisor(self) -> Any:
        return self._supervisor if self._supervisor is not None else get_supervisor()

    async def start_turn(
        self,
        user: User,
        session_id: str,
        prompt: str,
        attachments: list | None = None,
        *,
        mode: str = "queue",
        context_refs: list[dict] | None = None,
        context_text: str = "",
    ) -> dict[str, Any]:
        result = await self.supervisor().start_turn(
            user,
            session_id,
            prompt,
            attachments,
            mode=mode,
            context_refs=context_refs or None,
            context_text=context_text or "",
        )
        if not isinstance(result, dict):
            raise RuntimeError("agent runtime 返回无效结果")
        if not result.get("run_id"):
            input_id = result.get("input_id")
            if input_id:
                await self._cancel_queued_input(input_id)
            if result.get("queued"):
                raise HTTPException(
                    status_code=409,
                    detail="智能体会话正在运行，请先等待或取消上一轮",
                )
            raise RuntimeError("agent runtime 未返回 run_id")
        return {
            "run_id": str(result["run_id"]),
            "session_id": str(result.get("session_id") or session_id),
            "queued": bool(result.get("queued")),
        }

    async def _cancel_queued_input(self, input_id: Any) -> None:
        """取消 supervisor 在忙时顺手写入的排队输入，避免脱离 Amy bridge 的幽灵 turn。"""
        try:
            from src.build.service import BuildService  # noqa: PLC0415

            factory = self._session_factory
            if factory is None:
                from src.client import async_session as factory  # noqa: PLC0415
            async with factory() as db:
                await BuildService(db).finish_input(
                    UUID(str(input_id)), status="cancelled", error="agent_busy"
                )
        except Exception as exc:  # noqa: BLE001 清理失败只记录，仍返回明确 busy 错误
            config_logger.warning("cancel queued agent input failed: %s", exc)

    async def respond_interaction(
        self,
        user: User,
        session_id: str,
        interaction_id: str,
        response: dict[str, Any],
    ) -> dict[str, Any]:
        return await self.supervisor().respond_interaction(
            user, session_id, interaction_id, response
        )

    async def cancel_session(self, user: User, session_id: str) -> dict[str, Any]:
        return await self.supervisor().cancel_session(user, session_id)

    async def status(self) -> dict[str, Any]:
        return await self.supervisor().status()

    async def readiness(self, policy: Any) -> tuple[bool, str]:
        """检查 dsh runtime 与 build 模型是否可用；不可用时返回明确原因。"""
        try:
            sup = self.supervisor()
            ensure = getattr(sup, "ensure_profiles", None)
            if ensure is not None:
                try:
                    await ensure()
                except Exception as exc:  # noqa: BLE001
                    return False, f"dsh runtime 初始化失败：{exc}"
            status = await sup.status()
        except Exception as exc:  # noqa: BLE001
            return False, f"dsh runtime 不可用：{exc}"
        if not isinstance(status, dict):
            return False, "dsh runtime 状态不可用"
        if status.get("ready") is False:
            reason = status.get("profile_error") or "dsh runtime 未就绪"
            return False, str(reason)
        if status.get("build_bound") is False:
            return False, "build 模型未绑定（请在模型推理中绑定 build 角色）"
        if status.get("build_degraded"):
            # degraded 表示工具历史兼容性降级（如 OpenCode Go），不是不可用：
            # 仍由 dsh 执行完整工具链，并把警告带入 turn meta / UI。
            reason = status.get("build_degraded_reason") or "build 模型处于降级模式"
            return True, str(reason)
        return True, ""

    async def load_session_for_user(
        self,
        db: Any,
        user: User,
        session_id: str,
        *,
        allow_hidden: bool = True,
    ) -> BuildSession:
        """按属主读取会话；隐藏会话只有属主本人可读（否则 404）。"""
        from src.build.session_scope import is_hidden_session  # noqa: PLC0415

        try:
            session = await BuildService(db).get_session(user, session_id)
        except HTTPException:
            raise HTTPException(status_code=404, detail="会话不存在") from None
        if not allow_hidden and is_hidden_session(session):
            raise HTTPException(status_code=404, detail="会话不存在")
        return session

    async def iter_run_events(
        self,
        session_id: str,
        run_id: str,
        *,
        after_seq: int = 0,
        poll_interval: float = 0.15,
        timeout_seconds: float | None = None,
        max_turns: int | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """轮询 BuildEvent/live，产出归一化事件直到 run 终态/超时/超过轮次上限。"""
        from src.client import async_session  # noqa: PLC0415

        factory = self._session_factory or async_session
        sid = UUID(str(session_id))
        rid = UUID(str(run_id))
        last_seq = int(after_seq or 0)
        live_seen = ""
        steps = 0
        started = time.monotonic()
        while True:
            snapshot = live.snapshot(str(sid))
            live_text = str(snapshot.get("text") or "")
            if live_text and len(live_text) > len(live_seen) and live_text.startswith(live_seen):
                yield {"type": "token", "text": live_text[len(live_seen) :]}
                live_seen = live_text
            async with factory() as db:
                rows = (
                    await db.execute(
                        select(BuildEvent)
                        .where(
                            BuildEvent.session_id == sid,
                            BuildEvent.seq > last_seq,
                            or_(BuildEvent.run_id == rid, BuildEvent.run_id.is_(None)),
                        )
                        .order_by(BuildEvent.seq.asc())
                    )
                ).scalars().all()
                run = await db.get(BuildRun, rid)
            for row in rows:
                last_seq = max(last_seq, int(row.seq))
                data = _event_data(row.payload)
                if row.type == "step/start" and row.run_id == rid:
                    steps += 1
                    if max_turns is not None and steps > int(max_turns):
                        yield {
                            "type": "error",
                            "code": "max_turns",
                            "message": f"已达到最大轮次上限（{int(max_turns)}）",
                            "run_id": str(rid),
                        }
                        yield {
                            "type": "done",
                            "status": "max_turns",
                            "run_id": str(rid),
                        }
                        return
                event = normalize_event(
                    row.type,
                    data,
                    seq=int(row.seq),
                    run_id=str(row.run_id) if row.run_id else None,
                )
                if event is not None:
                    yield event
            if run is not None and run.status in TERMINAL_RUN_STATUSES:
                if run.status == "failed":
                    yield {
                        "type": "error",
                        "code": "agent_failed",
                        "message": redact_text(run.error or "运行失败", 300),
                        "run_id": str(rid),
                    }
                elif run.status in ("cancelled", "interrupted"):
                    yield {
                        "type": "cancelled",
                        "reason": run.status,
                        "run_id": str(rid),
                    }
                yield {"type": "done", "status": run.status, "run_id": str(rid)}
                return
            if timeout_seconds is not None and (time.monotonic() - started) > timeout_seconds:
                config_logger.warning(
                    "agent runtime event stream timeout session=%s run=%s", sid, rid
                )
                yield {
                    "type": "error",
                    "code": "timeout",
                    "message": "运行超时，请稍后重试",
                    "run_id": str(rid),
                }
                yield {"type": "done", "status": "timeout", "run_id": str(rid)}
                return
            await asyncio.sleep(poll_interval)


_agent_runtime: AgentRuntime | None = None


def get_agent_runtime() -> AgentRuntime:
    global _agent_runtime
    if _agent_runtime is None:
        _agent_runtime = AgentRuntime()
    return _agent_runtime
