"""公网 A2A 出站 v1：HTTPS + 管理员 host allowlist + 公网 IP 校验 + 有界响应。

只做主人显式登记的远端卡片/显式消息发送与手动远端任务刷新；不自动轮询、不自动
把远端响应注入 Amy/记忆/任务。测试可通过 monkeypatch `_resolve_host` 与 `_make_client`
离线覆盖安全拒绝与协议分支。
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import socket
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

import anyio
import httpx

MAX_CARD_BYTES = 64 * 1024
MAX_RPC_BYTES = 128 * 1024
MAX_RESPONSE_TEXT = 2000
MAX_ERROR_TEXT = 500
MAX_OUTBOUND_TEXT_CHARS = 2000
CARD_TIMEOUT_SECONDS = 10.0
RPC_TIMEOUT_SECONDS = 15.0
ALLOWED_PORT = 443


class OutboundError(Exception):
    """出站失败：policy=True 表示策略拒绝（不落失败记录），否则为远端/传输失败。"""

    def __init__(self, detail: str, *, status_code: int = 502, policy: bool = False):
        super().__init__(detail)
        self.detail = detail
        self.status_code = status_code
        self.policy = policy


def parse_allowed_hosts(raw: str | None) -> set[str]:
    hosts: set[str] = set()
    for item in str(raw or "").split(","):
        host = item.strip().lower().rstrip(".")
        if host:
            hosts.add(host)
    return hosts


def require_allowed_hosts(raw: str | None) -> set[str]:
    hosts = parse_allowed_hosts(raw)
    if not hosts:
        raise OutboundError(
            "A2A 出站未启用（未配置 AMETRINE_A2A_OUTBOUND_ALLOWED_HOSTS）",
            status_code=403,
            policy=True,
        )
    return hosts


def validate_https_url(url: str, allowed_hosts: set[str]) -> str:
    """校验 HTTPS + host allowlist，返回规范化主机名；不访问网络。"""
    text = str(url or "").strip()
    if not text or len(text) > 1024:
        raise OutboundError("URL 不合法", status_code=422, policy=True)
    parsed = urlsplit(text)
    if parsed.scheme.lower() != "https":
        raise OutboundError("仅允许 HTTPS 出站地址", status_code=422, policy=True)
    if parsed.username or parsed.password:
        raise OutboundError("URL 不允许携带凭据", status_code=422, policy=True)
    if not parsed.hostname:
        raise OutboundError("URL 缺少主机名", status_code=422, policy=True)
    try:
        port = parsed.port
    except ValueError as exc:
        raise OutboundError("URL 端口不合法", status_code=422, policy=True) from exc
    if port not in (None, ALLOWED_PORT):
        raise OutboundError("仅允许 HTTPS 默认端口 443", status_code=422, policy=True)
    host = parsed.hostname.lower().rstrip(".")
    if host not in allowed_hosts:
        raise OutboundError(
            "目标主机不在 A2A 出站白名单中", status_code=422, policy=True
        )
    return host


async def _resolve_host(host: str) -> list[str]:
    infos = await anyio.to_thread.run_sync(
        lambda: socket.getaddrinfo(host, ALLOWED_PORT, type=socket.SOCK_STREAM)
    )
    result: list[str] = []
    for info in infos:
        sockaddr = info[4]
        if sockaddr and sockaddr[0]:
            result.append(str(sockaddr[0]))
    return list(dict.fromkeys(result))


async def ensure_public_host(host: str) -> None:
    try:
        ips = await _resolve_host(host)
    except OSError as exc:
        raise OutboundError("无法解析目标主机", status_code=502) from exc
    if not ips:
        raise OutboundError("无法解析目标主机", status_code=502)
    for raw in ips:
        try:
            ip = ipaddress.ip_address(str(raw).split("%")[0])
        except ValueError as exc:
            raise OutboundError("目标主机解析结果不合法", status_code=422, policy=True) from exc
        if not ip.is_global:
            raise OutboundError(
                "目标主机解析到非公网地址，已拒绝", status_code=422, policy=True
            )


def _make_client(timeout: float) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        timeout=timeout,
        follow_redirects=False,
        trust_env=False,
    )


async def _request_bounded(
    method: str,
    url: str,
    *,
    json_body: dict[str, Any] | None,
    timeout: float,
    max_bytes: int,
) -> tuple[int, bytes]:
    try:
        async with _make_client(timeout) as client:
            async with client.stream(method, url, json=json_body) as response:
                if response.status_code in (301, 302, 303, 307, 308):
                    raise OutboundError(
                        "远端重定向已拒绝（不允许跟随重定向）",
                        status_code=422,
                        policy=True,
                    )
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    data.extend(chunk)
                    if len(data) > max_bytes:
                        raise OutboundError(
                            "远端响应超过大小上限", status_code=422, policy=False
                        )
                return response.status_code, bytes(data)
    except OutboundError:
        raise
    except httpx.TimeoutException as exc:
        raise OutboundError("远端请求超时", status_code=502) from exc
    except httpx.HTTPError as exc:
        raise OutboundError(
            f"远端请求失败：{type(exc).__name__}", status_code=502
        ) from exc


def _parse_json_object(data: bytes) -> dict[str, Any] | None:
    try:
        parsed = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _card_snapshot(card: dict[str, Any], endpoint_url: str) -> dict[str, Any]:
    name = " ".join(str(card.get("name") or "").split())[:200]
    skills: list[dict[str, str]] = []
    raw_skills = card.get("skills")
    if isinstance(raw_skills, list):
        for item in raw_skills[:20]:
            if isinstance(item, dict) and str(item.get("id") or "").strip():
                skills.append({"id": str(item["id"]).strip()[:80]})
    skill_ids = [item["id"] for item in skills]
    return {
        "name": name,
        "description": " ".join(str(card.get("description") or "").split())[:500],
        "version": str(card.get("version") or "")[:64],
        "endpoint_url": endpoint_url,
        "skills": skills,
        "public_request_intake": "public-request-intake" in skill_ids,
    }


async def fetch_remote_card(
    card_url: str, allowed_hosts: set[str]
) -> dict[str, Any]:
    clean_url = str(card_url or "").strip()
    card_host = validate_https_url(clean_url, allowed_hosts)
    await ensure_public_host(card_host)
    status, data = await _request_bounded(
        "GET",
        clean_url,
        json_body=None,
        timeout=CARD_TIMEOUT_SECONDS,
        max_bytes=MAX_CARD_BYTES,
    )
    if status != 200:
        raise OutboundError(f"远端 Agent Card HTTP {status}", status_code=502)
    card = _parse_json_object(data)
    if card is None:
        raise OutboundError("远端 Agent Card 不是合法 JSON 对象", status_code=502)
    name = " ".join(str(card.get("name") or "").split())
    if not name or len(name) > 200:
        raise OutboundError("远端 Agent Card 缺少合法 name", status_code=422)
    endpoint_url = str(
        card.get("url") or card.get("endpoint_url") or card.get("endpoint") or ""
    ).strip()
    endpoint_host = validate_https_url(endpoint_url, allowed_hosts)
    await ensure_public_host(endpoint_host)
    canonical = json.dumps(card, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    snapshot = _card_snapshot(card, endpoint_url)
    return {
        "card_url": clean_url,
        "endpoint_url": endpoint_url,
        "name": snapshot["name"],
        "description": snapshot["description"],
        "version": snapshot["version"],
        "skills": snapshot["skills"],
        "public_request_intake": snapshot["public_request_intake"],
        "card_sha256": digest,
        "card_snapshot": snapshot,
    }


def map_remote_state(state: str | None) -> str:
    clean = str(state or "").strip().lower()
    if clean == "submitted":
        return "sent"
    if clean in ("working", "input-required", "auth-required"):
        return "working"
    if clean == "completed":
        return "completed"
    if clean == "failed":
        return "failed"
    if clean in ("canceled", "cancelled"):
        return "canceled"
    if clean == "rejected":
        return "rejected"
    return "sent"


def extract_result_text(result: Any) -> str:
    if isinstance(result, str):
        return result[:MAX_RESPONSE_TEXT]
    if not isinstance(result, dict):
        return ""
    parts = result.get("parts")
    texts: list[str] = []
    if isinstance(parts, list):
        for part in parts:
            if not isinstance(part, dict):
                continue
            kind = str(part.get("kind") or part.get("type") or "text").strip().lower()
            value = part.get("text")
            if kind == "text" and isinstance(value, str):
                texts.append(value)
    if texts:
        return "\n".join(texts)[:MAX_RESPONSE_TEXT]
    if isinstance(result.get("text"), str):
        return str(result["text"])[:MAX_RESPONSE_TEXT]
    return ""


def build_send_payload(
    message_id: str, text: str, *, public_request_intake: bool
) -> dict[str, Any]:
    params: dict[str, Any] = {
        "message": {
            "role": "user",
            "messageId": message_id,
            "parts": [{"kind": "text", "text": text}],
        }
    }
    if public_request_intake:
        params["metadata"] = {"skill": "public-request-intake"}
    return {
        "jsonrpc": "2.0",
        "id": message_id,
        "method": "message/send",
        "params": params,
    }


def _rpc_error_message(payload: dict[str, Any]) -> str | None:
    error = payload.get("error")
    if error is None:
        return None
    if isinstance(error, dict):
        code = error.get("code")
        message = str(error.get("message") or "远端返回错误")
        text = f"{message}（{code}）" if code is not None else message
    else:
        text = str(error)
    return " ".join(text.split())[:MAX_ERROR_TEXT]


async def send_remote_message(
    endpoint_url: str,
    payload: dict[str, Any],
    *,
    allowed_hosts: set[str],
) -> dict[str, Any]:
    clean_url = str(endpoint_url or "").strip()
    host = validate_https_url(clean_url, allowed_hosts)
    await ensure_public_host(host)
    try:
        status, data = await _request_bounded(
            "POST",
            clean_url,
            json_body=payload,
            timeout=RPC_TIMEOUT_SECONDS,
            max_bytes=MAX_RPC_BYTES,
        )
    except OutboundError as exc:
        if exc.policy:
            raise
        return {
            "status": "failed",
            "remote_task_id": None,
            "remote_state": None,
            "response_text": "",
            "error": exc.detail[:MAX_ERROR_TEXT],
        }
    if status != 200:
        return {
            "status": "failed",
            "remote_task_id": None,
            "remote_state": None,
            "response_text": "",
            "error": f"远端 HTTP {status}",
        }
    body = _parse_json_object(data)
    if body is None:
        return {
            "status": "failed",
            "remote_task_id": None,
            "remote_state": None,
            "response_text": "",
            "error": "远端响应不是合法 JSON-RPC",
        }
    err = _rpc_error_message(body)
    if err:
        return {
            "status": "failed",
            "remote_task_id": None,
            "remote_state": None,
            "response_text": "",
            "error": err,
        }
    result = body.get("result")
    if isinstance(result, dict) and (
        result.get("kind") == "task" or isinstance(result.get("status"), dict)
    ):
        status_obj = result.get("status") if isinstance(result.get("status"), dict) else {}
        remote_state = str(status_obj.get("state") or "submitted")[:32]
        task_id = str(result.get("id") or "").strip()[:128]
        return {
            "status": map_remote_state(remote_state),
            "remote_task_id": task_id or None,
            "remote_state": remote_state,
            "response_text": "",
            "error": "",
        }
    if result is None:
        return {
            "status": "failed",
            "remote_task_id": None,
            "remote_state": None,
            "response_text": "",
            "error": "远端响应缺少 result",
        }
    return {
        "status": "completed",
        "remote_task_id": None,
        "remote_state": None,
        "response_text": extract_result_text(result),
        "error": "",
    }


async def fetch_remote_task(
    endpoint_url: str,
    payload: dict[str, Any],
    *,
    allowed_hosts: set[str],
) -> dict[str, Any]:
    clean_url = str(endpoint_url or "").strip()
    host = validate_https_url(clean_url, allowed_hosts)
    await ensure_public_host(host)
    status, data = await _request_bounded(
        "POST",
        clean_url,
        json_body=payload,
        timeout=RPC_TIMEOUT_SECONDS,
        max_bytes=MAX_RPC_BYTES,
    )
    if status != 200:
        raise OutboundError(f"远端 HTTP {status}", status_code=502)
    body = _parse_json_object(data)
    if body is None:
        raise OutboundError("远端响应不是合法 JSON-RPC", status_code=502)
    err = _rpc_error_message(body)
    if err:
        raise OutboundError(err, status_code=502)
    result = body.get("result")
    if not isinstance(result, dict):
        raise OutboundError("远端响应缺少 task", status_code=502)
    status_obj = result.get("status") if isinstance(result.get("status"), dict) else {}
    remote_state = str(status_obj.get("state") or "unknown")[:32]
    return {
        "status": map_remote_state(remote_state),
        "remote_state": remote_state,
        "response_text": extract_result_text(result),
    }


def new_message_id() -> str:
    return str(uuid4())
