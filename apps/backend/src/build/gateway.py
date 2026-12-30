"""Ametrine Build 的本地 OpenAI 兼容网关。

dsh 只看到 `http://127.0.0.1:<port>/api/build/gateway/v1` 与一个短期 token；
真正的 Provider 地址、密钥、OpenCode Go 请求头与用量归属都留在 Ametrine 进程内。

这里故意不套 `OpenAICompatBackend.chat`：它只保留少量生成参数，会把 dsh 必需的
`tools` / `tool_choice` / `response_format` 丢掉。转发层直接复制白名单字段，
并复用 providers 的出站连接/请求头规则和 usage 台账。
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from uuid import uuid4

import anyio
import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy import select
from src.client import async_session
from src.inference import auth as inference_auth
from src.inference import bindings, crypto, providers
from src.inference import usage as inference_usage
from src.inference.backends import base as provider_base
from src.middleware.logger import config_logger
from src.models import User
from src.user.auth.service import is_admin
from src.user.quota import enforce_user_quota

from . import build_models

route_gateway = APIRouter(prefix="/build/gateway/v1")


RUNTIME_GRANT_TTL_SECONDS = 2 * 60 * 60


@dataclass(frozen=True)
class GatewayGrant:
    token: str
    user_id: int
    tenant_id: Optional[int]
    session_id: Optional[str]
    jti: Optional[str] = None
    workspace_id: Optional[str] = None
    device_id: Optional[str] = None
    device_key_version: Optional[int] = None
    audience: str = ""
    scopes: tuple[str, ...] = ()
    act: tuple[dict[str, Any], ...] = ()
    acl_epoch: int = 0
    user_token_version: int = 0
    parent_jti: Optional[str] = None
    expires_at: Optional[datetime] = None


_GRANTS: dict[str, GatewayGrant] = {}
_GRANTS_LOCK = threading.Lock()


def issue_grant(
    *,
    user_id: int,
    tenant_id: Optional[int] = None,
    session_id: Optional[str] = None,
    workspace_id: Optional[str] = None,
    scopes: Optional[tuple[str, ...] | list[str]] = None,
    audience: str = "build.runtime",
    ttl_seconds: int = RUNTIME_GRANT_TTL_SECONDS,
    acl_epoch: int = 0,
    user_token_version: int = 0,
    device_id: Optional[str] = None,
    device_key_version: Optional[int] = None,
    act: Optional[tuple[dict[str, Any], ...] | list[dict[str, Any]]] = None,
    parent_jti: Optional[str] = None,
) -> GatewayGrant:
    from src.capability.service import (  # noqa: PLC0415
        RUNTIME_BASE_SCOPES,
        encode_capability_token,
    )

    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(seconds=max(1, int(ttl_seconds)))
    jti = str(uuid4())
    scope_tuple = tuple(scopes) if scopes is not None else tuple(RUNTIME_BASE_SCOPES)
    act_tuple = tuple(dict(item) for item in (act or ()))
    aud = audience or "build.runtime"
    claims = {
        "typ": "capability",
        "jti": jti,
        "sub": str(int(user_id)),
        "tid": int(tenant_id) if tenant_id is not None else None,
        "dev": str(device_id) if device_id is not None else None,
        "wid": str(workspace_id) if workspace_id is not None else None,
        "sid": str(session_id) if session_id is not None else None,
        "pjti": parent_jti,
        "aud": aud,
        "scope": list(scope_tuple),
        "act": list(act_tuple),
        "acl_epoch": int(acl_epoch or 0),
        "utv": int(user_token_version or 0),
        "iat": int(now.timestamp()),
        "exp": int(expires_at.timestamp()),
    }
    token = encode_capability_token(claims)
    grant = GatewayGrant(
        token=token,
        user_id=int(user_id),
        tenant_id=tenant_id,
        session_id=session_id,
        jti=jti,
        workspace_id=str(workspace_id) if workspace_id is not None else None,
        device_id=str(device_id) if device_id is not None else None,
        device_key_version=device_key_version,
        audience=aud,
        scopes=scope_tuple,
        act=act_tuple,
        acl_epoch=int(acl_epoch or 0),
        user_token_version=int(user_token_version or 0),
        parent_jti=parent_jti,
        expires_at=expires_at,
    )
    with _GRANTS_LOCK:
        _GRANTS[grant.token] = grant
    return grant


async def issue_runtime_grant(
    db,
    user,
    *,
    session_id: str,
    workspace_id: Optional[str] = None,
    extra_scopes: tuple[str, ...] | list[str] = (),
) -> GatewayGrant:
    """签发并登记 runtime 能力令牌（带 act 链/scope/audience/acl_epoch）。"""
    from src.capability.service import RUNTIME_BASE_SCOPES, CapabilityService  # noqa: PLC0415
    from src.tenant_scope import acl_epoch_for_tenant  # noqa: PLC0415

    scopes = tuple(RUNTIME_BASE_SCOPES) + tuple(extra_scopes or ())
    epoch = await acl_epoch_for_tenant(db, getattr(user, "tenant_id", None))
    grant = issue_grant(
        user_id=user.id,
        tenant_id=getattr(user, "tenant_id", None),
        session_id=session_id,
        workspace_id=workspace_id,
        scopes=scopes,
        audience="build.runtime",
        acl_epoch=epoch,
        user_token_version=int(getattr(user, "token_version", 0) or 0),
        act=({"type": "runtime", "id": str(session_id)},),
    )
    await CapabilityService(db).register_gateway_grant(grant)
    return grant


def revoke_grant(token: str | None) -> None:
    if not token:
        return
    with _GRANTS_LOCK:
        _GRANTS.pop(token, None)


def grant_for(token: str | None) -> GatewayGrant | None:
    if not token:
        return None
    with _GRANTS_LOCK:
        return _GRANTS.get(token)


async def authorize_grant(
    token: str | None,
    *,
    audience: str = "build.runtime",
    required_scopes: tuple[str, ...] | list[str] = (),
    required_session_id: Optional[str] = None,
    required_agent_id: Optional[str] = None,
    db=None,
) -> GatewayGrant | None:
    """统一校验 runtime/委托能力令牌；非 capability 的旧式/测试 grant 走内存兼容。"""
    if not token:
        return None
    from src.capability.service import CAP_TOKEN_PREFIX, CapabilityService  # noqa: PLC0415

    if token.startswith(CAP_TOKEN_PREFIX):
        try:
            if db is None:
                async with async_session() as session:
                    ctx = await CapabilityService(session).verify(
                        token,
                        audience=audience,
                        required_scopes=required_scopes,
                        required_session_id=required_session_id,
                        required_agent_id=required_agent_id,
                    )
            else:
                ctx = await CapabilityService(db).verify(
                    token,
                    audience=audience,
                    required_scopes=required_scopes,
                    required_session_id=required_session_id,
                    required_agent_id=required_agent_id,
                )
        except HTTPException as exc:
            config_logger.warning("capability token rejected: %s", exc.detail)
            return None
        return GatewayGrant(
            token=token,
            user_id=ctx.user_id,
            tenant_id=ctx.tenant_id,
            session_id=ctx.session_id,
            jti=ctx.jti,
            workspace_id=ctx.workspace_id,
            device_id=ctx.device_id,
            audience=ctx.audience,
            scopes=ctx.scopes,
            act=ctx.act,
            acl_epoch=ctx.acl_epoch,
            parent_jti=ctx.parent_jti,
            expires_at=ctx.expires_at,
        )
    grant = grant_for(token)
    if grant is None:
        return None
    if grant.expires_at is not None:
        exp = grant.expires_at
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
        if exp <= datetime.now(timezone.utc):
            return None
    if grant.audience and audience and grant.audience != audience and grant.audience != "*":
        return None
    if grant.scopes:
        from src.capability.service import scope_allowed  # noqa: PLC0415

        if any(not scope_allowed(grant.scopes, item) for item in required_scopes):
            return None
    if required_agent_id is not None:
        from src.capability.service import act_has_agent  # noqa: PLC0415

        if not act_has_agent(grant.act, grant.tenant_id, required_agent_id):
            return None
    return grant


def _bearer(request: Request) -> str | None:
    raw = request.headers.get("authorization") or ""
    if raw.lower().startswith("bearer "):
        return raw[7:].strip() or None
    return request.headers.get("x-ametrine-build-token")


def _openai_error(status: int, message: str, *, kind: str = "invalid_request_error") -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"error": {"message": message, "type": kind, "code": None}},
    )


DEFAULT_GATEWAY_MAX_CONCURRENCY = 2
DEFAULT_GATEWAY_RATE_PER_MIN = 120


def _env_positive_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value > 0 else default


def gateway_limits() -> tuple[int, int]:
    return (
        _env_positive_int(
            "AMETRINE_BUILD_GATEWAY_MAX_CONCURRENCY", DEFAULT_GATEWAY_MAX_CONCURRENCY
        ),
        _env_positive_int(
            "AMETRINE_BUILD_GATEWAY_RATE_PER_MIN", DEFAULT_GATEWAY_RATE_PER_MIN
        ),
    )


class _UserGate:
    """每用户 in-flight 与请求速率闸门（单后端进程内存）。

    配额管的是「已经用了多少」，这里管的是「同时/短时间能打多少」。两者都要有：
    拿到 runtime token 的 agent 可以并发 curl，配额在请求前查不到还没落账的用量。
    管理员豁免与配额一致：管理员要能在别人被限时继续诊断。
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._inflight: dict[int, int] = {}
        self._tokens: dict[int, float] = {}
        self._updated: dict[int, float] = {}

    def try_acquire(
        self, user_id: int, *, max_concurrency: int, rate_per_min: int
    ) -> str | None:
        now = time.monotonic()
        with self._lock:
            inflight = self._inflight.get(user_id, 0)
            if inflight >= max_concurrency:
                return "concurrency"
            capacity = float(rate_per_min)
            tokens = self._tokens.get(user_id, capacity)
            last = self._updated.get(user_id, now)
            tokens = min(capacity, tokens + (now - last) * (capacity / 60.0))
            if tokens < 1.0:
                self._tokens[user_id] = tokens
                self._updated[user_id] = now
                return "rate"
            self._tokens[user_id] = tokens - 1.0
            self._updated[user_id] = now
            self._inflight[user_id] = inflight + 1
            return None

    def release(self, user_id: int) -> None:
        with self._lock:
            remaining = self._inflight.get(user_id, 0) - 1
            if remaining > 0:
                self._inflight[user_id] = remaining
            else:
                self._inflight.pop(user_id, None)

    def reset(self) -> None:
        with self._lock:
            self._inflight.clear()
            self._tokens.clear()
            self._updated.clear()


_GATE = _UserGate()


def gateway_gate_acquire(user) -> JSONResponse | None:
    if is_admin(user):
        return None
    max_concurrency, rate_per_min = gateway_limits()
    reason = _GATE.try_acquire(
        int(user.id), max_concurrency=max_concurrency, rate_per_min=rate_per_min
    )
    if reason is None:
        return None
    if reason == "concurrency":
        return _openai_error(
            429,
            f"构建网关并发数已达上限（{max_concurrency}），请等待当前请求结束",
            kind="rate_limit_error",
        )
    return _openai_error(
        429,
        f"构建网关请求速率已达上限（{rate_per_min} 次/分钟），请稍后再试",
        kind="rate_limit_error",
    )


def gateway_gate_release(user) -> None:
    if is_admin(user):
        return
    _GATE.release(int(user.id))


def _has_usage(raw_usage: Any) -> bool:
    canonical, _source = inference_usage.normalize_usage(raw_usage)
    return canonical is not None


def _estimate_usage(payload: dict, completion_text: str = "") -> dict:
    """provider 没回 usage 时的兜底计量。

    没有它，直连 token 请求可以挑一个不返回 usage 的 provider 永远不增长配额；
    估算口径与聊天配额一致（约 4 字符/token），宁可略高也不留零成本通道。
    """
    try:
        prompt_text = json.dumps(payload.get("messages") or [], ensure_ascii=False)
    except Exception:  # noqa: BLE001
        prompt_text = ""
    return {
        "input_tokens": max(1, len(prompt_text) // 4),
        "output_tokens": max(1, len(completion_text) // 4) if completion_text else 0,
    }


def _completion_text(data: Any) -> str:
    if not isinstance(data, dict):
        return ""
    choices = data.get("choices") or []
    if not choices or not isinstance(choices[0], dict):
        return ""
    message = choices[0].get("message") or {}
    return _text_of(message.get("content")) if isinstance(message, dict) else ""


async def _upstream_headers(spec: bindings.BindingSpec, grant: GatewayGrant) -> tuple[str, dict[str, str]]:
    base = providers.default_base_url_for(spec.provider_kind, spec.base_url or "")
    base = (base or "").strip().rstrip("/")
    if not base:
        raise provider_base.ProviderUnavailable(
            f"Provider「{spec.provider_name}」没有配置 base_url"
        )
    headers: dict[str, str] = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "User-Agent": providers.app_user_agent(),
    }
    if spec.provider_kind == providers.XINFERENCE:
        token = await anyio.to_thread.run_sync(inference_auth.bearer)
        headers["Authorization"] = f"Bearer {token}"
    else:
        if spec.credential_ciphertext is not None and spec.provider_id is not None:
            key = crypto.decrypt(
                spec.credential_ciphertext,
                spec.credential_nonce,  # type: ignore[arg-type]
                aad=crypto.aad_for(spec.provider_id),
            )
            headers["Authorization"] = f"Bearer {key}"
        for key, value in dict((spec.extra or {}).get("headers") or {}).items():
            if isinstance(key, str) and isinstance(value, str) and key.lower() != "authorization":
                headers[key] = value
        if providers.is_opencode_go_target(spec.provider_kind, spec.base_url or ""):
            headers.setdefault("User-Agent", providers.app_user_agent())
            headers[providers.OPENCODE_GO_SESSION_HEADER] = (
                grant.session_id or f"ametrine-build-{grant.user_id}"
            )
    return base, headers


async def _authorize_user(
    user_id: int, *, tenant_id: int | None = None
) -> tuple[User | None, JSONResponse | None]:
    async with async_session() as session:
        user = await session.get(User, user_id)
        if user is None or not user.is_active:
            return None, _openai_error(403, "构建账号不可用", kind="permission_error")
        if tenant_id is not None:
            from src.models import TenantMember  # noqa: PLC0415
            from src.user.auth.service import apply_active_tenant  # noqa: PLC0415

            member = (
                await session.execute(
                    select(TenantMember.id).where(
                        TenantMember.user_id == user.id,
                        TenantMember.tenant_id == int(tenant_id),
                    )
                )
            ).scalar_one_or_none()
            if member is None:
                return None, _openai_error(
                    403, "构建会话所属租户的成员资格已失效", kind="permission_error"
                )
            apply_active_tenant(user, int(tenant_id))
        from src.rls import activate_rls_tenant  # noqa: PLC0415

        await activate_rls_tenant(
            session, int(tenant_id) if tenant_id is not None else None
        )
        try:
            await enforce_user_quota(session, user)
        except HTTPException as exc:
            if exc.status_code == 429:
                return None, _openai_error(429, str(exc.detail), kind="rate_limit_error")
            return None, _openai_error(403, str(exc.detail), kind="permission_error")
        return user, None


# dsh / pi-ai 会发这些字段；不在白名单里的（stream_options 之外）一律不透传，
# 避免把客户端自造的字段原样打到上游。
_FORWARD_FIELDS = (
    "messages",
    "tools",
    "tool_choice",
    "parallel_tool_calls",
    "temperature",
    "top_p",
    "max_tokens",
    "max_completion_tokens",
    "stop",
    "presence_penalty",
    "frequency_penalty",
    "seed",
    "response_format",
    "reasoning_effort",
    "stream",
    "stream_options",
    "user",
)


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict):
                if isinstance(part.get("text"), str):
                    parts.append(part["text"])
                elif part.get("type") == "input_text" and isinstance(part.get("text"), str):
                    parts.append(part["text"])
        return "\n".join(parts)
    if content is None:
        return ""
    return json.dumps(content, ensure_ascii=False)


def _normalize_messages(messages: list) -> list:
    """把 dsh/pi-ai 的通用消息形状收成 OpenAI 兼容上游能接受的形状。

    实测 OpenCode Go 会拒绝 `content: null` 的 assistant 工具调用消息
    （Responses 风格校验：input/7/output 必须是 string/array/schema）。
    A 端只在这里做无损的文字归一；带图片的多段内容保持数组并补 type。
    """
    out: list = []
    for raw in messages:
        if not isinstance(raw, dict):
            continue
        msg = dict(raw)
        role = msg.get("role")
        content = msg.get("content")
        if role == "assistant" and msg.get("tool_calls") is not None and not content:
            msg["content"] = ""
        elif role in ("tool", "function"):
            msg["content"] = _text_of(content)
        elif isinstance(content, list):
            normalized = []
            typed = True
            for part in content:
                if not isinstance(part, dict):
                    typed = False
                    break
                piece = dict(part)
                if "type" not in piece:
                    piece["type"] = "text"
                    typed = True
                normalized.append(piece)
            msg["content"] = normalized if typed and any(p.get("type") != "text" for p in normalized) else _text_of(content)
        out.append(msg)
    return out


def _strip_state_fields(messages: list) -> list:
    """去掉 pi-ai 的跨协议状态字段；工具调用历史本身保留。"""
    out: list = []
    for raw in messages:
        if not isinstance(raw, dict):
            continue
        msg = dict(raw)
        msg.pop("reasoning_details", None)
        msg.pop("provider_metadata", None)
        out.append(msg)
    return out


def _flatten_tool_history(messages: list) -> list:
    """把原生工具调用历史改写成纯文本，供无法回放工具调用的上游使用。

    实测部分 OpenCode Go 上游请求会在历史里出现 assistant.tool_calls 后返回 400
    （`input/N/output must be string` 等校验错误）。网关先正常回放原生工具历史，
    只有上游真的拒绝时才把工具调用与结果改写成文字重试一次，避免所有会话都无条件
    丢失工具参数。`reasoning_details` 仍会在 OpenCode Go 目标上被剥离。
    """
    names: dict[str, str] = {}
    out: list = []
    for raw in messages:
        if not isinstance(raw, dict):
            continue
        msg = dict(raw)
        role = msg.get("role")
        msg.pop("reasoning_details", None)
        msg.pop("provider_metadata", None)
        if role == "assistant":
            calls = msg.get("tool_calls") or []
            if calls:
                lines = [_text_of(msg.get("content"))]
                for call in calls:
                    if not isinstance(call, dict):
                        continue
                    fn = call.get("function") or {}
                    name = str(fn.get("name") or "tool")
                    if call.get("id"):
                        names[str(call["id"])] = name
                    lines.append(f"[tool call {name}] {fn.get('arguments') or '{}'}")
                msg["content"] = "\n".join(line for line in lines if line)
                msg.pop("tool_calls", None)
            if msg.get("content") is None:
                msg["content"] = ""
        elif role in ("tool", "function"):
            name = names.get(str(msg.get("tool_call_id") or "")) or msg.get("name") or "tool"
            text = _text_of(msg.get("content"))
            out.append(
                {
                    "role": "user",
                    "content": f"[tool result {name}]\n{text[:20000]}",
                }
            )
            continue
        out.append(msg)
    return out


def _has_tool_history(messages: list) -> bool:
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        if msg.get("role") in ("tool", "function"):
            return True
        if msg.get("role") == "assistant" and msg.get("tool_calls"):
            return True
    return False


_VARIANT_PROTECTED_KEYS = {"model", "messages", "stream", "tools", "tool_choice"}


def _apply_variant(payload: dict, variant: Optional[dict]) -> dict:
    """把模型变体（命名请求预设）叠加到上游请求体上；变体优先于会话级参数。"""
    if not isinstance(variant, dict):
        return payload
    extra = variant.get("body")
    if isinstance(extra, dict):
        for key, value in extra.items():
            if not isinstance(key, str) or key in _VARIANT_PROTECTED_KEYS:
                continue
            payload[key] = value
    if "reasoning_effort" in variant:
        effort = variant.get("reasoning_effort")
        if isinstance(effort, str):
            if effort:
                payload["reasoning_effort"] = effort
            else:
                payload.pop("reasoning_effort", None)
    return payload


def _upstream_payload(
    body: dict,
    spec: bindings.BindingSpec,
    *,
    reasoning_effort: Optional[str] = None,
    flatten_opencode_go: bool = False,
    variant: Optional[dict] = None,
) -> dict:
    payload = {k: body[k] for k in _FORWARD_FIELDS if k in body}
    raw_messages = body.get("messages") or []
    if providers.is_opencode_go_target(spec.provider_kind, spec.base_url or ""):
        messages = _normalize_messages(_strip_state_fields(raw_messages))
        if flatten_opencode_go:
            messages = _normalize_messages(_flatten_tool_history(messages))
    else:
        # 原生工具调用 provider：原样保留 assistant.tool_calls / tool 消息结构。
        messages = [
            dict(msg) if isinstance(msg, dict) else msg for msg in raw_messages
        ]
    payload["messages"] = messages
    payload["model"] = spec.model
    if reasoning_effort is not None:
        if reasoning_effort == "":
            payload.pop("reasoning_effort", None)
        else:
            payload["reasoning_effort"] = reasoning_effort
    payload.setdefault("stream", False)
    if payload.get("stream"):
        payload.setdefault("stream_options", {"include_usage": True})
    return _apply_variant(payload, variant)


def _upstream_payload_variants(
    body: dict,
    spec: bindings.BindingSpec,
    *,
    reasoning_effort: Optional[str] = None,
    variant: Optional[dict] = None,
) -> list[dict]:
    """OpenCode Go 有工具历史时：先原生回放，再准备一份有损文字降级后备。"""
    native = _upstream_payload(
        body, spec, reasoning_effort=reasoning_effort, variant=variant
    )
    if (
        providers.is_opencode_go_target(spec.provider_kind, spec.base_url or "")
        and _has_tool_history(native.get("messages") or [])
    ):
        return [
            native,
            _upstream_payload(
                body,
                spec,
                reasoning_effort=reasoning_effort,
                flatten_opencode_go=True,
                variant=variant,
            ),
        ]
    return [native]


def _should_fallback_status(status: int) -> bool:
    return status == 429 or 500 <= status <= 599


def _attempt_error_line(target: build_models.BuildTarget, status: int | None, text: str = "") -> str:
    label = f"{target.provider_name}/{target.model}"
    if status is None:
        return f"{label}: 连接失败"
    snippet = " ".join((text or "").split())[:160]
    return f"{label}: HTTP {status}" + (f"（{snippet}）" if snippet else "")


def _exhausted_message(targets: list[build_models.BuildTarget], errors: list[str]) -> str:
    detail = "；".join(errors) if errors else "未知错误"
    return f"所有 Build 模型候选均失败（共 {len(targets)} 个）：{detail}"


def _final_failure_message(
    targets: list[build_models.BuildTarget],
    target: build_models.BuildTarget,
    status: Optional[int],
    text: str,
    attempts: list[str],
) -> str:
    if len(targets) <= 1:
        if status is None:
            return f"连不上 Provider「{target.provider_name}」"
        return _provider_error_message(target.spec, status, text)
    return _exhausted_message(targets, attempts)


def _anchor_headers(target: build_models.BuildTarget, attempt_index: int) -> dict[str, str]:
    headers: dict[str, str] = {}
    if target.degraded:
        headers["X-Ametrine-Degraded"] = "opencode-go"
    if attempt_index > 0:
        headers["X-Ametrine-Build-Model"] = target.model
        headers["X-Ametrine-Fallback-Attempt"] = str(attempt_index + 1)
    return headers


def _note_attempt(target: build_models.BuildTarget, attempt_index: int, stage: str) -> None:
    if attempt_index > 0:
        config_logger.info(
            "build gateway fallback %s attempt=%s provider=%s model=%s",
            stage,
            attempt_index + 1,
            target.provider_name,
            target.model,
        )
    if target.degraded:
        config_logger.warning(
            "build gateway using degraded OpenCode Go provider model=%s reason=%s",
            target.model,
            target.degraded_reason,
        )


async def _resolve_build_chain(
    spec: bindings.BindingSpec, grant: GatewayGrant
) -> build_models.BuildChain:
    try:
        chain = await build_models.resolve_chain_for_session_id(spec, grant.session_id)
        if chain.chain:
            return chain
    except Exception as exc:  # noqa: BLE001
        config_logger.warning(
            "build gateway chain resolve failed for %s: %s", grant.session_id, exc
        )
    primary = build_models.primary_target(spec)
    return build_models.BuildChain(selected=primary, chain=[primary], candidates=[primary])


def _resolve_build_spec() -> tuple[Optional[bindings.BindingSpec], Optional[JSONResponse]]:
    """Build 只走 build 绑定；未绑定/停用时明确 503，不静默回退到 llm。"""
    spec = bindings.current_spec("build")
    if spec is None:
        return None, _openai_error(
            503,
            "Build 专用模型尚未绑定；请管理员到管理台「模型推理」绑定 build 角色后再试"
            "（Build 不会自动回退到 llm）。",
            kind="service_unavailable",
        )
    if not spec.provider_enabled:
        return None, _openai_error(
            503,
            f"Provider「{spec.provider_name}」已停用，Build 无法调用模型。",
            kind="service_unavailable",
        )
    return spec, None


def _client(url: str) -> httpx.AsyncClient:
    proxy = providers.proxy_for_url(url)
    timeout = httpx.Timeout(connect=10.0, read=600.0, write=30.0, pool=10.0)
    if proxy:
        return httpx.AsyncClient(timeout=timeout, proxy=proxy, trust_env=False)
    return httpx.AsyncClient(timeout=timeout, trust_env=False)


def _transport_retry_count() -> int:
    raw = os.environ.get("AMETRINE_BUILD_GATEWAY_TRANSPORT_RETRIES")
    if raw is None:
        return 2
    try:
        value = int(raw)
    except ValueError:
        return 2
    return max(0, min(value, 5))


def _transport_retry_delay() -> float:
    raw = os.environ.get("AMETRINE_BUILD_GATEWAY_RETRY_DELAY")
    if raw is None:
        return 0.5
    try:
        value = float(raw)
    except ValueError:
        return 0.5
    return max(0.0, min(value, 30.0))


async def _sleep_transport_retry(attempt: int) -> None:
    delay = _transport_retry_delay() * (2 ** attempt)
    if delay > 0:
        await asyncio.sleep(delay)


async def _post_with_transport_retry(
    url: str, headers: dict[str, str], payload: dict
) -> httpx.Response:
    attempts = _transport_retry_count() + 1
    last_exc: Optional[Exception] = None
    for attempt in range(attempts):
        try:
            async with _client(url) as client:
                return await client.post(url, headers=headers, json=payload)
        except httpx.TransportError as exc:
            last_exc = exc
            if attempt + 1 < attempts:
                config_logger.warning(
                    "build gateway transport retry %s/%s: %s",
                    attempt + 1,
                    attempts - 1,
                    exc,
                )
                await _sleep_transport_retry(attempt)
    assert last_exc is not None
    raise last_exc


async def _open_stream_with_transport_retry(
    url: str, headers: dict[str, str], payload: dict
) -> tuple[httpx.AsyncClient, httpx.Response]:
    attempts = _transport_retry_count() + 1
    last_exc: Optional[Exception] = None
    for attempt in range(attempts):
        client = _client(url)
        try:
            upstream_request = client.build_request(
                "POST", url, headers=headers, json=payload
            )
            response = await client.send(upstream_request, stream=True)
            return client, response
        except httpx.TransportError as exc:
            last_exc = exc
            await client.aclose()
            if attempt + 1 < attempts:
                config_logger.warning(
                    "build gateway transport retry %s/%s: %s",
                    attempt + 1,
                    attempts - 1,
                    exc,
                )
                await _sleep_transport_retry(attempt)
    assert last_exc is not None
    raise last_exc


async def _usage_record(
    spec: bindings.BindingSpec,
    raw_usage: Any,
    t0: float,
    *,
    payload: dict | None = None,
    completion_text: str = "",
    status: str = "ok",
    error_class: str | None = None,
    http_status: int | None = None,
) -> None:
    """同步写一条 `inference_usage`，让下一次请求的配额检查立刻看到它。

    走 `inference_usage.prepare` 而不是 `record()` 的异步队列：队列要等 flusher
    才落库，直连 token 的并发请求会在这段窗口里全部通过配额。写入失败只记日志，
    不能打断推理本身。
    """
    estimated = False
    if not _has_usage(raw_usage) and payload is not None:
        raw_usage = _estimate_usage(payload, completion_text)
        estimated = True
    rec = inference_usage.prepare(
        role="llm",
        model=spec.model,
        provider_kind=spec.provider_kind,
        provider_id=spec.provider_id,
        raw_usage=raw_usage,
        latency_ms=int((time.monotonic() - t0) * 1000),
        status=status,
        error_class=error_class,
        http_status=http_status,
        estimated=estimated,
        origin="build",
    )
    try:
        async with async_session() as db:
            await inference_usage.write_records(db, [rec])
    except Exception as exc:  # noqa: BLE001
        config_logger.warning("build gateway usage write failed: %s", exc)


@route_gateway.get("/models")
async def models(request: Request):
    grant = await authorize_grant(
        _bearer(request),
        audience="build.runtime",
        required_scopes=("build:gateway",),
    )
    if grant is None:
        return _openai_error(401, "Build gateway token 无效", kind="authentication_error")
    spec = bindings.current_spec("build")
    if spec is None:
        return {
            "object": "list",
            "data": [
                {
                    "id": "ametrine-build",
                    "object": "model",
                    "owned_by": "ametrine",
                    "degraded": False,
                }
            ],
        }
    targets = [build_models.primary_target(spec)]
    try:
        async with async_session() as db:
            targets = await build_models.candidates_for_spec(db, spec)
    except Exception as exc:  # noqa: BLE001
        config_logger.warning("build gateway model list load failed: %s", exc)
    return {
        "object": "list",
        "data": [
            {
                "id": target.model,
                "object": "model",
                "owned_by": "ametrine",
                "degraded": target.degraded,
                **(
                    {"degraded_reason": target.degraded_reason}
                    if target.degraded
                    else {}
                ),
                "metadata": dict(target.metadata),
            }
            for target in targets
        ],
    }


@route_gateway.post("/chat/completions")
async def chat_completions(request: Request):
    grant = await authorize_grant(
        _bearer(request),
        audience="build.runtime",
        required_scopes=("build:gateway",),
    )
    if grant is None:
        return _openai_error(401, "Build gateway token 无效", kind="authentication_error")
    user, quota_error = await _authorize_user(
        grant.user_id, tenant_id=grant.tenant_id
    )
    if quota_error is not None:
        return quota_error

    gate_error = gateway_gate_acquire(user)
    if gate_error is not None:
        return gate_error
    handed_to_stream = False
    try:
        try:
            body = await request.json()
        except Exception:
            return _openai_error(400, "请求体不是合法 JSON")
        if not isinstance(body, dict) or not isinstance(body.get("messages"), list):
            return _openai_error(400, "chat/completions 需要 messages 数组")

        spec, spec_error = _resolve_build_spec()
        if spec_error is not None or spec is None:
            return spec_error
        chain = await _resolve_build_chain(spec, grant)
        targets = list(chain.chain or [chain.selected])
        reasoning_effort = chain.reasoning_effort
        stream = bool(body.get("stream"))
        attempts: list[str] = []
        last_status: Optional[int] = None

        for index, target in enumerate(targets):
            try:
                base, headers = await _upstream_headers(target.spec, grant)
            except provider_base.ProviderError as exc:
                return _openai_error(503, str(exc), kind="service_unavailable")
            except crypto.CryptoUnavailable as exc:
                return _openai_error(503, str(exc), kind="service_unavailable")
            url = f"{base}/chat/completions"
            payloads = _upstream_payload_variants(
                body,
                target.spec,
                reasoning_effort=reasoning_effort,
                variant=chain.variant if target is chain.selected else None,
            )
            payload = payloads[0]
            _note_attempt(target, index, "selected")
            t0 = time.monotonic()
            has_more = index + 1 < len(targets)

            if not stream:
                try:
                    response = None
                    for variant_index, candidate_payload in enumerate(payloads):
                        payload = candidate_payload
                        response = await _post_with_transport_retry(
                            url, headers, candidate_payload
                        )
                        if response.status_code == 400 and variant_index + 1 < len(payloads):
                            config_logger.warning(
                                "build gateway %s rejected native tool history (HTTP 400); "
                                "retrying with flattened history: %s",
                                target.provider_name,
                                " ".join(response.text.split())[:200],
                            )
                            continue
                        break
                    assert response is not None
                except Exception as exc:  # noqa: BLE001
                    with inference_usage.scope(
                        user_id=grant.user_id, conversation_id=grant.session_id
                    ):
                        await _usage_record(
                            target.spec,
                            None,
                            t0,
                            payload=payload,
                            status="error",
                            error_class=type(exc).__name__,
                        )
                    attempts.append(_attempt_error_line(target, None))
                    last_status = None
                    config_logger.warning(
                        "build gateway transport error for %s: %s",
                        target.provider_name,
                        exc,
                    )
                    if has_more:
                        continue
                    return _openai_error(
                        503,
                        _final_failure_message(targets, target, None, "", attempts),
                        kind="service_unavailable",
                    )
                try:
                    data = response.json()
                except Exception:
                    data = None
                with inference_usage.scope(user_id=grant.user_id, conversation_id=grant.session_id):
                    await _usage_record(
                        target.spec,
                        (data or {}).get("usage") if isinstance(data, dict) else None,
                        t0,
                        payload=payload,
                        completion_text=_completion_text(data),
                        status="ok" if response.status_code < 400 else "error",
                        error_class=None if response.status_code < 400 else f"http_{response.status_code}",
                        http_status=response.status_code,
                    )
                if response.status_code >= 400:
                    if _should_fallback_status(response.status_code):
                        attempts.append(
                            _attempt_error_line(target, response.status_code, response.text)
                        )
                        last_status = response.status_code
                        if has_more:
                            config_logger.warning(
                                "build gateway upstream HTTP %s from %s/%s; trying fallback",
                                response.status_code,
                                target.provider_name,
                                target.model,
                            )
                            continue
                        return _openai_error(
                            429 if last_status == 429 else 502,
                            _final_failure_message(
                                targets, target, last_status, response.text, attempts
                            ),
                            kind="provider_error",
                        )
                    message = _provider_error_message(
                        target.spec, response.status_code, response.text
                    )
                    return _openai_error(
                        response.status_code if response.status_code in (400, 401, 403, 404, 409, 422, 429) else 502,
                        message,
                        kind="provider_error",
                    )
                if data is None:
                    return _openai_error(502, "Provider 返回了非 JSON 响应", kind="provider_error")
                return JSONResponse(
                    status_code=200,
                    content=data,
                    headers=_anchor_headers(target, index) or None,
                )

            # 流式：先建立上游连接，拿到状态码后再决定是否进入 SSE。
            client = None
            response = None
            try:
                for variant_index, candidate_payload in enumerate(payloads):
                    payload = candidate_payload
                    client, response = await _open_stream_with_transport_retry(
                        url, headers, candidate_payload
                    )
                    if response.status_code == 400 and variant_index + 1 < len(payloads):
                        try:
                            rejected = (await response.aread()).decode("utf-8", "replace")
                        finally:
                            await response.aclose()
                            await client.aclose()
                            client = None
                            response = None
                        config_logger.warning(
                            "build gateway %s rejected native tool history (HTTP 400); "
                            "retrying with flattened history: %s",
                            target.provider_name,
                            " ".join(rejected.split())[:200],
                        )
                        continue
                    break
                assert client is not None and response is not None
            except Exception as exc:  # noqa: BLE001
                if response is not None:
                    await response.aclose()
                if client is not None:
                    await client.aclose()
                config_logger.warning(
                    "build gateway transport error for %s: %s",
                    target.provider_name,
                    exc,
                )
                with inference_usage.scope(user_id=grant.user_id, conversation_id=grant.session_id):
                    await _usage_record(
                        target.spec,
                        None,
                        t0,
                        payload=payload,
                        status="error",
                        error_class=type(exc).__name__,
                    )
                attempts.append(_attempt_error_line(target, None))
                last_status = None
                if has_more:
                    continue
                return _openai_error(
                    503,
                    _final_failure_message(targets, target, None, "", attempts),
                    kind="service_unavailable",
                )

            if response.status_code >= 400:
                try:
                    text = (await response.aread()).decode("utf-8", "replace")
                finally:
                    await response.aclose()
                    await client.aclose()
                if response.status_code == 400:
                    config_logger.warning("build gateway upstream 400 shape: %s", _shape(payload.get("messages") or []))
                with inference_usage.scope(user_id=grant.user_id, conversation_id=grant.session_id):
                    await _usage_record(
                        target.spec,
                        None,
                        t0,
                        payload=payload,
                        status="error",
                        error_class=f"http_{response.status_code}",
                        http_status=response.status_code,
                    )
                if _should_fallback_status(response.status_code):
                    attempts.append(
                        _attempt_error_line(target, response.status_code, text)
                    )
                    last_status = response.status_code
                    if has_more:
                        continue
                    return _openai_error(
                        429 if last_status == 429 else 502,
                        _final_failure_message(
                            targets, target, last_status, text, attempts
                        ),
                        kind="provider_error",
                    )
                return _openai_error(
                    response.status_code if response.status_code in (400, 401, 403, 404, 409, 422, 429) else 502,
                    _provider_error_message(target.spec, response.status_code, text),
                    kind="provider_error",
                )

            response_headers = {
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
                **_anchor_headers(target, index),
            }

            def build_passthrough(
                *,
                response_obj: httpx.Response = response,
                client_obj: httpx.AsyncClient = client,
                target_spec: bindings.BindingSpec = target.spec,
                target_payload: dict = payload,
                started: float = t0,
            ):
                async def passthrough():
                    raw_usage: Any = None
                    stream_text: list[str] = []
                    failed = False
                    try:
                        with inference_usage.scope(user_id=grant.user_id, conversation_id=grant.session_id):
                            try:
                                async for line in response_obj.aiter_lines():
                                    if line.startswith("data: "):
                                        chunk = line[6:].strip()
                                        if chunk and chunk != "[DONE]":
                                            try:
                                                parsed = json.loads(chunk)
                                                if isinstance(parsed, dict):
                                                    if parsed.get("usage"):
                                                        raw_usage = parsed["usage"]
                                                    for choice in parsed.get("choices") or []:
                                                        delta = (choice or {}).get("delta") or {}
                                                        piece = delta.get("content")
                                                        if isinstance(piece, str):
                                                            stream_text.append(piece)
                                            except Exception:  # noqa: BLE001
                                                pass
                                    yield (line + "\n").encode("utf-8")
                            except Exception as exc:  # noqa: BLE001
                                failed = True
                                config_logger.warning("build gateway stream interrupted: %s", exc)
                                yield (
                                    "data: "
                                    + json.dumps(
                                        {"error": {"message": "构建模型流中断", "type": "provider_error"}},
                                        ensure_ascii=False,
                                    )
                                    + "\n\n"
                                ).encode("utf-8")
                            finally:
                                await _usage_record(
                                    target_spec,
                                    raw_usage,
                                    started,
                                    payload=target_payload,
                                    completion_text="".join(stream_text),
                                    status="error" if failed else "ok",
                                    error_class="stream_interrupted" if failed else None,
                                )
                    finally:
                        await response_obj.aclose()
                        await client_obj.aclose()
                        gateway_gate_release(user)

                return passthrough()

            handed_to_stream = True
            return StreamingResponse(
                build_passthrough(),
                media_type="text/event-stream",
                headers=response_headers,
            )

        return _openai_error(
            502,
            _exhausted_message(targets, attempts),
            kind="provider_error",
        )
    finally:
        if not handed_to_stream:
            gateway_gate_release(user)


def _shape(messages: list) -> list:
    out = []
    for i, msg in enumerate(messages):
        if not isinstance(msg, dict):
            out.append({"i": i, "type": type(msg).__name__})
            continue
        content = msg.get("content")
        out.append(
            {
                "i": i,
                "role": msg.get("role"),
                "content": type(content).__name__,
                "keys": sorted(msg.keys()),
                "tool_calls": [
                    {
                        "name": (tc.get("function") or {}).get("name"),
                        "args": type((tc.get("function") or {}).get("arguments")).__name__,
                    }
                    for tc in (msg.get("tool_calls") or [])
                    if isinstance(tc, dict)
                ],
            }
        )
    return out


def _provider_error_message(spec: bindings.BindingSpec, status: int, text: str) -> str:
    snippet = " ".join((text or "").split())[:300]
    if status in (401, 403):
        return (
            f"Provider「{spec.provider_name}」拒绝了密钥（HTTP {status}）。"
            "到管理台「模型推理」更新该 Provider 的 API Key。"
        )
    if status == 429:
        return f"Provider「{spec.provider_name}」限流或额度不足（HTTP 429）。"
    if status == 404:
        return f"Provider「{spec.provider_name}」没有模型「{spec.model}」（HTTP 404）。"
    return (
        f"Provider「{spec.provider_name}」返回 HTTP {status}"
        + (f"：{snippet}" if snippet else "")
    )
