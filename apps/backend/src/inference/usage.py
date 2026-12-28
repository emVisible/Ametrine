"""推理用量台账：单点在适配层记录，异步落库。

为什么放在适配层：provider 返回的 usage 只有那一层看得到；让每条路由/服务各自记得记录
一定会漏（Ametrine 已经因为「谁记得谁负责」吃过 `user.*_token_used` 的亏）。
适配器调用 `record(...)` 只入内存队列（线程安全），后台 flusher 每秒落库。

口径：
* 保留 provider 原始 usage（`raw_usage`）用于对账；规范字段供汇总。
* 缓存桶不重叠：`cache_read_tokens` 是输入的一部分，单列；不改变 `input_tokens` 的总量口径。
* 拿不到 usage（断流/超时/老 provider 不回）→ `usage_source='missing'`，数值留 NULL 不写 0。
* 只记计量与状态，不存 prompt / 回答正文 / 请求头。
"""

from __future__ import annotations

import contextlib
import contextvars
import queue
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, Optional
from uuid import uuid4

from sqlalchemy import case, func, or_, select

from src.middleware.logger import config_logger

_QUEUE: "queue.Queue[dict]" = queue.Queue(maxsize=10000)

_CTX: contextvars.ContextVar[dict] = contextvars.ContextVar("inference_usage_ctx", default={})
_SUPPRESS: contextvars.ContextVar[bool] = contextvars.ContextVar("inference_usage_suppress", default=False)


def enter(*, user_id: Optional[int] = None, conversation_id: Optional[str] = None) -> None:
    """在当前请求任务里设定归属（无需 with 包裹整段路由时用；contextvar 随任务结束而失效）。"""
    _CTX.set({"user_id": user_id, "conversation_id": conversation_id})


@contextlib.contextmanager
def suppress():
    """探针/维度探测这类非业务调用：不写用量台账（它们不该在统计里冒出来）。"""
    token = _SUPPRESS.set(True)
    try:
        yield
    finally:
        _SUPPRESS.reset(token)


@contextlib.contextmanager
def scope(*, user_id: Optional[int] = None, conversation_id: Optional[str] = None):
    """把当前请求的用户/会话绑到 contextvar；传给线程池的副本（anyio 会复制上下文）。"""
    token = _CTX.set({"user_id": user_id, "conversation_id": conversation_id})
    try:
        yield
    finally:
        _CTX.reset(token)


def new_request_id() -> str:
    return uuid4().hex


def normalize_usage(raw: Any) -> tuple[Optional[dict], str]:
    """把各家 usage 形状归一成规范字段。返回 (canonical | None, source)。

    三套形状的判别顺序很重要：OpenAI 风格是 `prompt_tokens`/`completion_tokens`；
    Anthropic 风格是 `input_tokens`/`output_tokens` + `cache_read_input_tokens`；
    本系统规范形状也是 `input_tokens`/`output_tokens`，但缓存字段叫 `cache_read_tokens` /
    `cache_write_tokens`。先认前两者，剩下的才当规范形状。
    """
    if not isinstance(raw, dict) or not raw:
        return None, "missing"

    has_openai = "prompt_tokens" in raw or "completion_tokens" in raw
    has_anthropic_cache = "cache_read_input_tokens" in raw or "cache_creation_input_tokens" in raw
    has_canonical_cache = "cache_read_tokens" in raw or "cache_write_tokens" in raw

    if has_openai:
        prompt = _int_or_none(raw.get("prompt_tokens"))
        completion = _int_or_none(raw.get("completion_tokens"))
        details = raw.get("prompt_tokens_details") or {}
        cache_read = _int_or_none(
            details.get("cached_tokens") if isinstance(details, dict) else None
        )
        c_details = raw.get("completion_tokens_details") or {}
        reasoning = _int_or_none(
            c_details.get("reasoning_tokens") if isinstance(c_details, dict) else None
        )
    elif has_anthropic_cache or (not has_canonical_cache and "input_tokens" in raw):
        # Anthropic 的 input_tokens 只计未命中缓存的部分；缓存读/写是同一请求输入的
        # 其余部分。规范口径 input_tokens 是总输入（与 OpenAI prompt_tokens 对齐），
        # 否则配额与成本都会漏掉缓存命中的绝大部分上下文。
        raw_input = _int_or_none(raw.get("input_tokens"))
        completion = _int_or_none(raw.get("output_tokens"))
        cache_read = _int_or_none(raw.get("cache_read_input_tokens"))
        cache_write = _int_or_none(raw.get("cache_creation_input_tokens"))
        reasoning = _int_or_none(raw.get("reasoning_tokens"))
        prompt = None
        if raw_input is not None or cache_read is not None or cache_write is not None:
            prompt = (raw_input or 0) + (cache_read or 0) + (cache_write or 0)
        out = {
            "input_tokens": prompt,
            "output_tokens": completion,
            "cache_read_tokens": cache_read,
            "cache_write_tokens": cache_write,
            "reasoning_tokens": reasoning,
        }
        return (out, "reported") if any(v is not None for v in out.values()) else (None, "missing")
    else:
        out = {
            "input_tokens": _int_or_none(raw.get("input_tokens")),
            "output_tokens": _int_or_none(raw.get("output_tokens")),
            "cache_read_tokens": _int_or_none(raw.get("cache_read_tokens")),
            "cache_write_tokens": _int_or_none(raw.get("cache_write_tokens")),
            "reasoning_tokens": _int_or_none(raw.get("reasoning_tokens")),
        }
        return (out, "reported") if any(v is not None for v in out.values()) else (None, "missing")

    if prompt is None and completion is None:
        return None, "missing"
    if cache_read is None:
        cache_read = _int_or_none(raw.get("cache_read_tokens"))
    cache_write = _int_or_none(raw.get("cache_write_tokens"))
    out = {
        "input_tokens": prompt,
        "output_tokens": completion,
        "cache_read_tokens": cache_read,
        "cache_write_tokens": cache_write,
        "reasoning_tokens": reasoning,
    }
    return out, "reported"


def _int_or_none(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _clean_raw(raw: Any) -> Optional[dict]:
    """只保留数值型字段，避免把奇怪的嵌套结构/字符串写进库。"""
    if not isinstance(raw, dict):
        return None
    out: Dict[str, Any] = {}
    for k, v in raw.items():
        if isinstance(v, (int, float, bool)) or v is None:
            out[k] = v
        elif isinstance(v, dict):
            nested = _clean_raw(v)
            if nested:
                out[k] = nested
    return out or None


def prepare(
    *,
    role: str,
    model: str,
    provider_kind: str = "",
    provider_id: Optional[int] = None,
    raw_usage: Any = None,
    latency_ms: Optional[int] = None,
    status: str = "ok",
    error_class: Optional[str] = None,
    request_id: Optional[str] = None,
    http_status: Optional[int] = None,
    estimated: bool = False,
    origin: str = "chat",
) -> dict:
    """把一次调用归一成可直接落库的 `InferenceUsage` 行（不入队）。

    网关需要在返回前同步写一行，下一次请求的配额检查才能立刻看到它；
    `record()` 的异步队列适合普通推理，但不适合做「直连 token 请求累积后 429」的闸门。
    """
    ctx = _CTX.get() or {}
    canonical, source = normalize_usage(raw_usage)
    if estimated and canonical is not None:
        source = "estimated"
    rec = {
        "request_id": request_id or new_request_id(),
        "user_id": ctx.get("user_id"),
        "conversation_id": ctx.get("conversation_id"),
        "origin": origin,
        "role": role,
        "provider_id": provider_id,
        "provider_kind": provider_kind or "",
        "model": (model or "")[:160],
        "input_tokens": canonical.get("input_tokens") if canonical else None,
        "output_tokens": canonical.get("output_tokens") if canonical else None,
        "cache_read_tokens": canonical.get("cache_read_tokens") if canonical else None,
        "cache_write_tokens": canonical.get("cache_write_tokens") if canonical else None,
        "reasoning_tokens": canonical.get("reasoning_tokens") if canonical else None,
        "usage_source": source,
        "raw_usage": _clean_raw(raw_usage),
        "latency_ms": int(latency_ms) if latency_ms is not None else None,
        "status": status,
        "error_class": error_class,
    }
    if http_status is not None and rec["raw_usage"] is None:
        rec["raw_usage"] = {"http_status": int(http_status)}
    return rec


def record(
    *,
    role: str,
    model: str,
    provider_kind: str = "",
    provider_id: Optional[int] = None,
    raw_usage: Any = None,
    latency_ms: Optional[int] = None,
    status: str = "ok",
    error_class: Optional[str] = None,
    request_id: Optional[str] = None,
    http_status: Optional[int] = None,
    estimated: bool = False,
) -> None:
    """入队一条用量。调用方不阻塞、不抛异常（记账失败不能打断推理本身）。"""
    if _SUPPRESS.get():
        return
    rec = prepare(
        role=role,
        model=model,
        provider_kind=provider_kind,
        provider_id=provider_id,
        raw_usage=raw_usage,
        latency_ms=latency_ms,
        status=status,
        error_class=error_class,
        request_id=request_id,
        http_status=http_status,
        estimated=estimated,
    )
    try:
        _QUEUE.put_nowait(rec)
    except queue.Full:
        # 丢最旧的一条而不是最新：统计宁可缺旧数据，也别在堆积时永远丢掉刚发生的
        try:
            _QUEUE.get_nowait()
            _QUEUE.put_nowait(rec)
        except Exception:  # noqa: BLE001
            config_logger.warning("inference usage queue full, dropping one record")


def drain(limit: int = 200) -> list[dict]:
    out: list[dict] = []
    for _ in range(limit):
        try:
            out.append(_QUEUE.get_nowait())
        except queue.Empty:
            break
    return out


async def write_records(session, records: Iterable[dict]) -> int:
    from src.models import InferenceUsage  # noqa: PLC0415

    n = 0
    for rec in records:
        session.add(InferenceUsage(**rec))
        n += 1
    if n:
        await session.commit()
    return n


async def flush_once(limit: int = 200) -> int:
    records = drain(limit)
    if not records:
        return 0
    from src.client import async_session  # noqa: PLC0415

    try:
        async with async_session() as session:
            return await write_records(session, records)
    except Exception as exc:  # noqa: BLE001 落库失败只记一笔，不重试风暴
        config_logger.warning("inference usage flush failed (%d records): %s", len(records), exc)
        return 0


async def flush_loop(interval: float = 1.0) -> None:
    import anyio

    while True:
        await anyio.sleep(interval)
        try:
            await flush_once()
        except Exception:  # noqa: BLE001 后台任务不许把应用带崩
            continue


async def summary(session, *, days: int = 7, mode: Optional[str] = None) -> Dict[str, Any]:
    from src.models import InferenceUsage  # noqa: PLC0415

    since = datetime.now(timezone.utc) - timedelta(days=max(1, min(int(days), 90)))
    stmt = (
        select(
            InferenceUsage.role,
            InferenceUsage.provider_id,
            InferenceUsage.provider_kind,
            InferenceUsage.model,
            func.count().label("requests"),
            func.sum(case((InferenceUsage.status != "ok", 1), else_=0)).label("errors"),
            func.sum(
                case(
                    (
                        or_(
                            InferenceUsage.input_tokens.is_(None),
                            InferenceUsage.output_tokens.is_(None),
                        ),
                        1,
                    ),
                    else_=0,
                )
            ).label("missing_requests"),
            func.sum(InferenceUsage.input_tokens).label("input_tokens"),
            func.sum(InferenceUsage.output_tokens).label("output_tokens"),
            func.sum(InferenceUsage.cache_read_tokens).label("cache_read_tokens"),
            func.avg(InferenceUsage.latency_ms).label("avg_latency_ms"),
        )
        .where(InferenceUsage.created_at >= since)
        .group_by(
            InferenceUsage.role,
            InferenceUsage.provider_id,
            InferenceUsage.provider_kind,
            InferenceUsage.model,
        )
        .order_by(func.count().desc())
    )
    if mode == "local":
        stmt = stmt.where(InferenceUsage.provider_kind == "xinference")
    elif mode == "remote":
        stmt = stmt.where(InferenceUsage.provider_kind != "xinference")
    rows = (await session.execute(stmt)).all()
    items = []
    for row in rows:
        items.append(
            {
                "role": row.role,
                "provider_id": row.provider_id,
                "provider_kind": row.provider_kind,
                "model": row.model,
                "requests": int(row.requests or 0),
                "errors": int(row.errors or 0),
                "missing_requests": int(row.missing_requests or 0),
                "input_tokens": int(row.input_tokens or 0),
                "output_tokens": int(row.output_tokens or 0),
                "cache_read_tokens": int(row.cache_read_tokens or 0),
                "avg_latency_ms": round(float(row.avg_latency_ms), 1) if row.avg_latency_ms is not None else None,
            }
        )
    return {"days": days, "items": items}
