"""Provider 的存取、校验、连接测试与模型发现。

安全约定：
* 密钥只写不读：任何返回结构只有 `credential_hint`（后 4 位）与 `has_key`。
* base_url 校验挡住 SSRF 常见目标；本地/内网地址必须显式 `extra.local=true`
  （本地 Xinference 就在 127.0.0.1，不能一把全封）。
* 日志/异常消息不带密钥。
"""

from __future__ import annotations

import ipaddress
import socket
import time
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

import httpx
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from . import crypto

PROVIDER_KINDS = ("xinference", "openai_compatible", "opencode_go")
XINFERENCE = "xinference"
OPENAI_COMPATIBLE = "openai_compatible"
OPENCODE_GO = "opencode_go"
# OpenCode Go 的官方端点（https://opencode.ai/docs/console/go#endpoints）：
# OpenAI 兼容基地址用于 chat / embeddings，模型清单与订阅额度在 /inference/go/v1 下。
OPENCODE_GO_BASE_URL = "https://opencode.ai/inference/go/openai/v1"
OPENCODE_GO_MODELS_URL = "https://opencode.ai/inference/go/v1/models"
OPENCODE_GO_USAGE_URL = "https://opencode.ai/inference/go/v1/usage"
OPENCODE_GO_SESSION_HEADER = "x-opencode-session"
_NAME_MAX = 64
_URL_MAX = 512


def app_user_agent() -> str:
    """出站请求的 User-Agent：OpenCode Go 明确要求客户端标识自己，而不是通用 SDK 名。"""
    from src.version import APP_VERSION

    return f"Ametrine/{APP_VERSION}"


def is_opencode_go_target(kind: str, base_url: str) -> bool:
    """是否是 OpenCode Go 端点。

    显式 kind=opencode_go 当然算；兼容用户把通用 OpenAI Provider 的 base_url
    填成了 https://opencode.ai/inference/go/... 的情况，同样按 Go 规范补请求头，
    否则它只会收到 MissingSessionID 的 400。
    """
    if kind == OPENCODE_GO:
        return True
    parsed = urlparse((base_url or "").strip())
    host = (parsed.hostname or "").lower()
    path = (parsed.path or "").lower().rstrip("/")
    return host == "opencode.ai" and (path == "/inference/go" or path.startswith("/inference/go/"))


def opencode_go_headers(api_key: Optional[str], extra: Optional[dict] = None) -> Dict[str, str]:
    """OpenCode Go 管理类请求（模型清单/额度）的请求头：Bearer + 自己的 User-Agent。"""
    headers: Dict[str, str] = {
        "Accept": "application/json",
        "User-Agent": app_user_agent(),
    }
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    for k, v in dict((extra or {}).get("headers") or {}).items():
        if isinstance(k, str) and isinstance(v, str) and k.lower() != "authorization":
            headers[k] = v
    return headers


class ProviderError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


def proxy_for_url(url: str) -> Optional[str]:
    """按 .env 的 HTTP_PROXY/HTTPS_PROXY/NO_PROXY 选代理；忽略 ALL_PROXY。

    为什么要忽略 ALL_PROXY：本机环境常带 `ALL_PROXY=socks5://...`，httpx 读到它就会去
    要求 socksio（未安装）并直接 ImportError —— 应用里表现为「每个远程 provider 都连不上」。
    只认明确配置的 HTTP(S)_PROXY，且命中 NO_PROXY（含 localhost/127.0.0.1）时不走代理。
    """
    from src import config

    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    raw_no_proxy = str(getattr(config, "no_proxy", "") or "")
    if not raw_no_proxy:
        raw_no_proxy = "localhost,127.0.0.1"
    for item in raw_no_proxy.split(","):
        item = item.strip().lower().lstrip(".")
        if not item:
            continue
        if host == item or host.endswith("." + item):
            return None
    if host in ("localhost", "127.0.0.1", "::1"):
        return None
    if parsed.scheme == "https":
        return str(getattr(config, "https_proxy", "") or "") or None
    return str(getattr(config, "http_proxy", "") or "") or None


def make_http_client(url: str, *, read_timeout: float = 60.0, connect_timeout: float = 5.0) -> httpx.Client:
    """构造出站 httpx 客户端：trust_env=False（避免 ALL_PROXY socks），显式挂 HTTP(S) 代理。"""
    proxy = proxy_for_url(url)
    if proxy:
        return httpx.Client(
            timeout=httpx.Timeout(connect=connect_timeout, read=read_timeout, write=30.0, pool=10.0),
            proxy=proxy,
            trust_env=False,
        )
    return httpx.Client(
        timeout=httpx.Timeout(connect=connect_timeout, read=read_timeout, write=30.0, pool=10.0),
        trust_env=False,
    )


def default_base_url_for(kind: str, base_url: str) -> str:
    """kind 对应的实际基地址：xinference 留空回落到 .env，OpenCode Go 固定官方端点。"""
    if kind == XINFERENCE and not base_url:
        from src.config import xinference_addr  # noqa: PLC0415

        return xinference_addr
    if kind == OPENCODE_GO:
        return OPENCODE_GO_BASE_URL
    return base_url


def validate_base_url(url: str, extra: Optional[dict] = None) -> str:
    """校验并规范化 base_url。返回规范化后的值；不合法抛 ProviderError(422)。"""
    text = (url or "").strip()
    if not text:
        raise ProviderError("base_url 不能为空", 422)
    if len(text) > _URL_MAX:
        raise ProviderError(f"base_url 最长 {_URL_MAX} 字符", 422)
    parsed = urlparse(text)
    if parsed.scheme not in ("http", "https"):
        raise ProviderError("base_url 只接受 http:// 或 https://", 422)
    if parsed.username or parsed.password:
        raise ProviderError("base_url 里不能带用户名或密码，凭据请填在 API Key 一栏", 422)
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ProviderError("base_url 缺少主机名", 422)
    local_allowed = bool((extra or {}).get("local"))
    if not local_allowed and _is_private_host(host):
        raise ProviderError(
            "base_url 指向本机/内网地址。若这是你信任的本地或内网服务（如 Ollama、vLLM、"
            "本地 Xinference），请在 Provider 设置里勾选「本地/内网服务」。",
            422,
        )
    return text.rstrip("/")


def _ip_is_private(ip) -> bool:
    return bool(
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    )


def _is_private_host(host: str) -> bool:
    if host in ("localhost",) or host.endswith(".localhost"):
        return True
    if host in ("metadata.google.internal", "metadata"):
        return True
    try:
        return _ip_is_private(ipaddress.ip_address(host))
    except ValueError:
        pass
    # 域名：解析后任一地址落在内网/环回/链路本地等范围都拒绝（挡住指向内网的域名与 DNS rebinding；
    # 解析失败不拦，让真正的连接错误在调用时报出来）。
    try:
        infos = socket.getaddrinfo(host, None)
    except Exception:  # noqa: BLE001
        return False
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except (ValueError, IndexError, TypeError):
            continue
        if _ip_is_private(ip):
            return True
    return False


def aad_for(provider_id: int) -> bytes:
    return crypto.aad_for(provider_id)


def provider_key(row) -> Optional[str]:
    """解密 provider 的密钥；没存密钥返回 None。密钥未配置时抛 CryptoUnavailable。"""
    if row is None or getattr(row, "credential_ciphertext", None) is None:
        return None
    return crypto.decrypt(
        row.credential_ciphertext, row.credential_nonce, aad=aad_for(row.id)
    )


def provider_to_dict(row, bound_roles: Optional[List[str]] = None) -> Dict[str, Any]:
    return {
        "id": int(row.id),
        "name": row.name,
        "kind": row.kind,
        "base_url": row.base_url or "",
        "enabled": bool(row.enabled),
        "extra": dict(row.extra or {}),
        "credential_hint": row.credential_hint or "",
        "has_key": row.credential_ciphertext is not None,
        "credential_key_version": int(row.credential_key_version or 1),
        "bound_roles": list(bound_roles or []),
        "tenant_id": row.tenant_id,
    }


async def list_providers(session, bindings_snapshot: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    from src.models import InferenceProvider  # noqa: PLC0415

    rows = (await session.execute(select(InferenceProvider).order_by(InferenceProvider.id))).scalars().all()
    role_map: Dict[int, List[str]] = {}
    if bindings_snapshot:
        for item in bindings_snapshot.get("roles") or []:
            pid = item.get("provider_id")
            if pid is not None:
                role_map.setdefault(int(pid), []).append(item["role"])
    return [provider_to_dict(row, role_map.get(int(row.id), [])) for row in rows]


async def get_provider_row(session, provider_id: int):
    from src.models import InferenceProvider  # noqa: PLC0415

    return await session.get(InferenceProvider, int(provider_id))


async def create_provider(
    session,
    *,
    name: str,
    kind: str,
    base_url: str,
    api_key: Optional[str] = None,
    extra: Optional[dict] = None,
    enabled: bool = True,
    user_id: Optional[int] = None,
) -> Dict[str, Any]:
    from src.models import InferenceProvider  # noqa: PLC0415

    name = (name or "").strip()
    if not name:
        raise ProviderError("名称不能为空", 422)
    if len(name) > _NAME_MAX:
        raise ProviderError(f"名称最长 {_NAME_MAX} 字符", 422)
    if kind not in PROVIDER_KINDS:
        raise ProviderError(f"kind 只接受 {' / '.join(PROVIDER_KINDS)}", 422)
    extra = dict(extra or {})
    if kind == XINFERENCE:
        # 本地 Xinference 的地址与凭据由 .env 的 XINFERENCE_* 管；这里存了也不会被用到，
        # 所以直接拒绝而不是安静地存一个摆设。
        if (base_url or "").strip():
            raise ProviderError(
                "本地 Xinference 的地址由 .env 的 XINFERENCE_MAIN_ADDR 管理，不能在 Provider 里另填 base_url",
                422,
            )
        if (api_key or "").strip():
            raise ProviderError(
                "本地 Xinference 的凭据由 .env 的 XINFERENCE_ADMIN_USER / XINFERENCE_ADMIN_PASSWORD 管理，不能在这里填 API Key",
                422,
            )
        base_url = ""
    elif kind == OPENCODE_GO:
        url = (base_url or "").strip().rstrip("/")
        if url and url != OPENCODE_GO_BASE_URL:
            raise ProviderError(
                f"OpenCode Go 的 Base URL 固定为 {OPENCODE_GO_BASE_URL}，不用另填", 422
            )
        if not (api_key or "").strip():
            raise ProviderError("OpenCode Go 需要 OpenCode API Key（个人密钥或服务账号密钥）", 422)
        base_url = OPENCODE_GO_BASE_URL
    else:
        base_url = validate_base_url(base_url, extra)

    existing = (
        await session.execute(select(InferenceProvider).where(InferenceProvider.name == name))
    ).scalar_one_or_none()
    if existing is not None:
        raise ProviderError(f"已经有同名 Provider：{name}", 409)

    row = InferenceProvider(
        name=name,
        kind=kind,
        base_url=base_url,
        enabled=bool(enabled),
        extra=extra,
        created_by=user_id,
    )
    session.add(row)
    try:
        await session.flush()  # 拿 id（加密 AAD 要用）
    except IntegrityError as exc:
        await session.rollback()
        raise ProviderError(f"已经有同名 Provider：{name}", 409) from exc

    key = (api_key or "").strip()
    if key:
        try:
            ciphertext, nonce = crypto.encrypt(key, aad=aad_for(row.id))
        except crypto.CryptoUnavailable as exc:
            await session.rollback()
            raise ProviderError(str(exc), 503) from exc
        row.credential_ciphertext = ciphertext
        row.credential_nonce = nonce
        row.credential_hint = crypto.hint(key)
        row.credential_key_version = 1
    await session.commit()
    await session.refresh(row)
    return provider_to_dict(row)


async def update_provider(
    session,
    provider_id: int,
    *,
    name: Optional[str] = None,
    base_url: Optional[str] = None,
    api_key: Optional[str] = None,
    extra: Optional[dict] = None,
    enabled: Optional[bool] = None,
) -> Dict[str, Any]:
    from src.models import InferenceProvider  # noqa: PLC0415

    row = await session.get(InferenceProvider, int(provider_id))
    if row is None:
        raise ProviderError("Provider 不存在", 404)

    if name is not None:
        name = name.strip()
        if not name:
            raise ProviderError("名称不能为空", 422)
        if len(name) > _NAME_MAX:
            raise ProviderError(f"名称最长 {_NAME_MAX} 字符", 422)
        clash = (
            await session.execute(
                select(InferenceProvider).where(
                    InferenceProvider.name == name, InferenceProvider.id != row.id
                )
            )
        ).scalar_one_or_none()
        if clash is not None:
            raise ProviderError(f"已经有同名 Provider：{name}", 409)
        row.name = name

    merged_extra = dict(row.extra or {})
    if extra is not None:
        # 合并而不是整包替换：界面只改 local 一个键时不会顺手抹掉 headers / rerank_style 等
        merged_extra = {**merged_extra, **extra}
    key = (api_key or "").strip()
    if row.kind == XINFERENCE:
        if base_url is not None and base_url.strip():
            raise ProviderError(
                "本地 Xinference 的地址由 .env 的 XINFERENCE_MAIN_ADDR 管理，不能在这里改 base_url",
                422,
            )
        if key:
            raise ProviderError(
                "本地 Xinference 的凭据由 .env 的 XINFERENCE_ADMIN_USER / XINFERENCE_ADMIN_PASSWORD 管理，不能在这里改 API Key",
                422,
            )
        url = ""
    elif row.kind == OPENCODE_GO:
        candidate = (base_url if base_url is not None else row.base_url or "").strip().rstrip("/")
        if candidate and candidate != OPENCODE_GO_BASE_URL:
            raise ProviderError(
                f"OpenCode Go 的 Base URL 固定为 {OPENCODE_GO_BASE_URL}，不能修改", 422
            )
        url = OPENCODE_GO_BASE_URL
    else:
        url = (base_url if base_url is not None else row.base_url or "").strip().rstrip("/")
        # 无论这次改的是 base_url 还是 extra（例如关掉 local），都用合并后的最终状态重验一次
        url = validate_base_url(url, merged_extra)
    row.base_url = url
    if extra is not None:
        row.extra = merged_extra
    if enabled is not None:
        row.enabled = bool(enabled)

    # api_key: None 或 "" 表示不变；非空表示轮换（cred_rev +1，旧句柄失效）
    if key:
        try:
            ciphertext, nonce = crypto.encrypt(key, aad=aad_for(row.id))
        except crypto.CryptoUnavailable as exc:
            await session.rollback()
            raise ProviderError(str(exc), 503) from exc
        row.credential_ciphertext = ciphertext
        row.credential_nonce = nonce
        row.credential_hint = crypto.hint(key)
        row.credential_key_version = int(row.credential_key_version or 1) + 1
    await session.commit()
    await session.refresh(row)
    return provider_to_dict(row)


async def delete_provider(session, provider_id: int) -> None:
    from src.models import InferenceProvider, InferenceRoleBinding  # noqa: PLC0415

    row = await session.get(InferenceProvider, int(provider_id))
    if row is None:
        raise ProviderError("Provider 不存在", 404)
    bound = (
        await session.execute(
            select(InferenceRoleBinding.role).where(InferenceRoleBinding.provider_id == row.id)
        )
    ).scalars().all()
    if bound:
        raise ProviderError(
            f"该 Provider 正被角色 {'/'.join(bound)} 绑定；先把绑定换到别的 Provider 再删。", 409
        )
    await session.delete(row)
    await session.commit()


_MODEL_META_SCALAR_KEYS = (
    "context_window",
    "contextWindow",
    "context_length",
    "max_context_length",
    "context_size",
    "max_model_len",
    "max_tokens",
    "maxTokens",
    "max_output_tokens",
    "max_completion_tokens",
    "vision",
    "supports_vision",
    "supportsVision",
    "reasoning",
    "supports_reasoning",
    "supportsReasoning",
    "native_tools",
    "supports_tools",
    "supportsTools",
)
_MODEL_META_SEQ_KEYS = ("input", "modalities", "input_modalities")


def extract_model_metadata(entry: Any) -> Dict[str, Any]:
    """从模型发现条目里提取可用的元数据；不认识/非结构化字段不抄。"""
    if not isinstance(entry, dict):
        return {}
    out: Dict[str, Any] = {}
    for key in _MODEL_META_SCALAR_KEYS:
        if key not in entry:
            continue
        value = entry[key]
        if isinstance(value, (bool, int, float, str)):
            out[key] = value
    for key in _MODEL_META_SEQ_KEYS:
        if key not in entry:
            continue
        value = entry[key]
        if isinstance(value, (str, list, tuple, set)):
            out[key] = list(value) if isinstance(value, (list, tuple, set)) else value
    for key in ("model_info", "capabilities"):
        if isinstance(entry.get(key), dict):
            out[key] = dict(entry[key])
    limit = entry.get("limit")
    if isinstance(limit, dict):
        for key in ("context", "context_window", "context_length", "max_context_length", "context_size", "max_model_len"):
            value = limit.get(key)
            if isinstance(value, int) and not isinstance(value, bool) and value > 0:
                out.setdefault("context_window", value)
                break
        for key in ("output", "max_tokens", "max_output_tokens", "max_completion_tokens"):
            value = limit.get(key)
            if isinstance(value, int) and not isinstance(value, bool) and value > 0:
                out.setdefault("max_tokens", value)
                break
    return out


def probe_models(base_url: str, api_key: Optional[str], extra: Optional[dict] = None, timeout: float = 10.0) -> Dict[str, Any]:
    """GET {base}/models。返回 {"ok", "latency_ms", "models": [...], "detail"}；不抛网络异常。"""
    url = (base_url or "").rstrip("/") + "/models"
    headers = {"Accept": "application/json", "User-Agent": app_user_agent()}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    for k, v in (dict((extra or {}).get("headers") or {})).items():
        if isinstance(k, str) and isinstance(v, str) and k.lower() != "authorization":
            headers[k] = v
    t0 = time.monotonic()
    try:
        with make_http_client(url, read_timeout=timeout) as client:
            resp = client.get(url, headers=headers)
        ms = int((time.monotonic() - t0) * 1000)
        if resp.status_code in (401, 403):
            return {"ok": False, "latency_ms": ms, "models": [], "detail": f"Provider 拒绝了密钥（HTTP {resp.status_code}）"}
        if resp.status_code >= 400:
            return {"ok": False, "latency_ms": ms, "models": [], "detail": f"HTTP {resp.status_code}：{resp.text[:160]}"}
        body = resp.json()
        data = body.get("data") if isinstance(body, dict) else body
        models = []
        model_info: Dict[str, Dict[str, Any]] = {}
        if isinstance(data, list):
            for item in data:
                if isinstance(item, dict) and item.get("id"):
                    mid = str(item["id"])
                    models.append(mid)
                    meta = extract_model_metadata(item)
                    if meta:
                        model_info[mid] = meta
                elif isinstance(item, str):
                    models.append(item)
        out = {"ok": True, "latency_ms": ms, "models": sorted(models), "detail": f"{len(models)} 个模型"}
        if model_info:
            out["model_info"] = model_info
        return out
    except httpx.TimeoutException:
        return {"ok": False, "latency_ms": int((time.monotonic() - t0) * 1000), "models": [], "detail": "连接超时"}
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "latency_ms": int((time.monotonic() - t0) * 1000),
            "models": [],
            "detail": f"{type(exc).__name__}: {str(exc)[:120]}",
        }


def _parse_opencode_go_entries(body: Any) -> tuple[List[str], Dict[str, Dict[str, Any]]]:
    data = body.get("data") if isinstance(body, dict) else body
    out: List[str] = []
    info: Dict[str, Dict[str, Any]] = {}
    if isinstance(data, list):
        for item in data:
            if not isinstance(item, dict):
                continue
            mid = item.get("id")
            if not mid:
                continue
            mtype = str(item.get("type") or "").lower()
            if mtype and mtype not in ("chat", "embedding"):
                continue
            if str(mid) not in out:
                out.append(str(mid))
            meta = extract_model_metadata(item)
            if meta:
                info[str(mid)] = meta
    return out, info


def _parse_opencode_go_models(body: Any) -> List[str]:
    """从 /inference/go/v1/models 提取可绑定模型（对话 + 向量）。

    decision 模型（jev / gemini-decision / gpt-6-luna-decision）走的是 System One
    / Decisions 协议，不是 chat completions，留在下拉里只会让人绑上之后报错。
    """
    models, _info = _parse_opencode_go_entries(body)
    return models


def probe_opencode_go_models(
    api_key: Optional[str], extra: Optional[dict] = None, timeout: float = 10.0
) -> Dict[str, Any]:
    """OpenCode Go：按官方文档拉 /inference/go/v1/models，并过滤成可绑定清单。"""
    if not (api_key or "").strip():
        return {
            "ok": False,
            "latency_ms": 0,
            "models": [],
            "detail": "OpenCode Go 需要 OpenCode API Key（个人密钥或服务账号密钥）",
        }
    headers = opencode_go_headers(api_key, extra)
    t0 = time.monotonic()
    try:
        with make_http_client(OPENCODE_GO_MODELS_URL, read_timeout=timeout) as client:
            resp = client.get(OPENCODE_GO_MODELS_URL, headers=headers)
        ms = int((time.monotonic() - t0) * 1000)
        if resp.status_code in (401, 403):
            return {
                "ok": False,
                "latency_ms": ms,
                "models": [],
                "detail": f"OpenCode Go 拒绝了这个密钥（HTTP {resp.status_code}）：{resp.text[:160]}",
            }
        if resp.status_code >= 400:
            return {
                "ok": False,
                "latency_ms": ms,
                "models": [],
                "detail": f"HTTP {resp.status_code}：{resp.text[:160]}",
            }
        models, model_info = _parse_opencode_go_entries(resp.json())
        out = {
            "ok": True,
            "latency_ms": ms,
            "models": models,
            "detail": f"{len(models)} 个对话/向量模型",
        }
        if model_info:
            out["model_info"] = model_info
        return out
    except httpx.TimeoutException:
        return {"ok": False, "latency_ms": int((time.monotonic() - t0) * 1000), "models": [], "detail": "连接超时"}
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "latency_ms": int((time.monotonic() - t0) * 1000),
            "models": [],
            "detail": f"{type(exc).__name__}: {str(exc)[:120]}",
        }


def opencode_go_usage(row) -> Dict[str, Any]:
    """OpenCode Go 订阅额度：GET /inference/go/v1/usage（rolling / weekly / monthly 三档）。"""
    if row is None or getattr(row, "kind", "") != OPENCODE_GO:
        return {
            "ok": False,
            "latency_ms": 0,
            "usage": None,
            "detail": "只有 OpenCode Go 类型的 Provider 支持查询 Go 订阅额度",
        }
    try:
        key = provider_key(row)
    except crypto.CryptoUnavailable as exc:
        return {"ok": False, "latency_ms": 0, "usage": None, "detail": str(exc)}
    if not key:
        return {
            "ok": False,
            "latency_ms": 0,
            "usage": None,
            "detail": "还没有保存 API Key",
        }
    headers = opencode_go_headers(key, row.extra or {})
    t0 = time.monotonic()
    try:
        with make_http_client(OPENCODE_GO_USAGE_URL, read_timeout=10.0) as client:
            resp = client.get(OPENCODE_GO_USAGE_URL, headers=headers)
        ms = int((time.monotonic() - t0) * 1000)
        if resp.status_code in (401, 403):
            return {
                "ok": False,
                "latency_ms": ms,
                "usage": None,
                "detail": f"OpenCode Go 拒绝了密钥（HTTP {resp.status_code}）：{resp.text[:160]}",
            }
        if resp.status_code >= 400:
            return {
                "ok": False,
                "latency_ms": ms,
                "usage": None,
                "detail": f"HTTP {resp.status_code}：{resp.text[:160]}",
            }
        body = resp.json()
        usage = body.get("usage") if isinstance(body, dict) else None
        if not isinstance(usage, dict):
            return {
                "ok": False,
                "latency_ms": ms,
                "usage": None,
                "detail": "额度接口没有返回 usage 字段",
            }
        return {"ok": True, "latency_ms": ms, "usage": usage, "detail": ""}
    except httpx.TimeoutException:
        return {"ok": False, "latency_ms": int((time.monotonic() - t0) * 1000), "usage": None, "detail": "连接超时"}
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "latency_ms": int((time.monotonic() - t0) * 1000),
            "usage": None,
            "detail": f"{type(exc).__name__}: {str(exc)[:120]}",
        }


def test_connection(row) -> Dict[str, Any]:
    """只读探活：远程打 GET /models（不产生推理费用）；xinference 复用现有运行清单接口。"""
    try:
        key = provider_key(row)
    except crypto.CryptoUnavailable as exc:
        return {"ok": False, "latency_ms": 0, "models": [], "detail": str(exc)}
    if row.kind == XINFERENCE:
        from . import service as xin_service  # noqa: PLC0415

        t0 = time.monotonic()
        try:
            models = xin_service.running_models()
            return {
                "ok": True,
                "latency_ms": int((time.monotonic() - t0) * 1000),
                "models": [str(m.get("model_uid") or m.get("id") or "") for m in models if m],
                "detail": f"{len(models)} 个运行中的模型",
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False,
                "latency_ms": int((time.monotonic() - t0) * 1000),
                "models": [],
                "detail": f"{type(exc).__name__}: {str(exc)[:120]}",
            }
    if row.kind == OPENCODE_GO:
        return probe_opencode_go_models(key, row.extra or {})
    base = default_base_url_for(row.kind, row.base_url or "")
    return probe_models(base, key, row.extra or {})


def discover_models(row) -> Dict[str, Any]:
    return test_connection(row)
