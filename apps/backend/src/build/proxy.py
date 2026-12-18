"""每会话回环出网代理（HTTP/CONNECT 出口策略 + SSRF 防护 + 元数据审计）。

默认完全离线；只有项目/会话显式开启 `network.mode=allowlist`（列 hosts）或
`network.mode=full`（任意公网）时才启动。代理只监听 127.0.0.1 随机端口，
Seatbelt 只额外放行这个端口；未列域名/直接 IP/解析到私网或元数据地址的请求
一律拒绝。`full` 仍拒绝直接 IP、私网/回环/元数据地址，且只放行 80/443。
审计只写 host/方法/字节数/状态码，不记正文与头。
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import socket
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Iterable
from urllib.parse import urlsplit

from src.middleware.logger import config_logger

_DNS_TIMEOUT_SECONDS = 5.0
_CONNECT_TIMEOUT_SECONDS = 5.0
_CONNECT_STAGGER_SECONDS = 0.2


class ProxyDenied(Exception):
    def __init__(self, reason: str, detail: str = ""):
        super().__init__(detail or reason)
        self.reason = reason
        self.detail = detail


@dataclass(frozen=True)
class AllowEntry:
    host: str
    port: int | None


def allow_local_enabled() -> bool:
    """仅测试用：允许 allowlist 里的 localhost 解析到环回地址（生产默认拒绝）。"""
    return os.environ.get("AMETRINE_BUILD_PROXY_ALLOW_LOCAL") == "1"


def parse_allowlist(hosts: Iterable[str]) -> list[AllowEntry]:
    out: list[AllowEntry] = []
    for raw in hosts or []:
        text = str(raw).strip().lower()
        if not text:
            continue
        host = text
        port: int | None = None
        if ":" in text and text.count(":") == 1:
            host, port_text = text.split(":", 1)
            if port_text.isdigit():
                port = int(port_text)
        out.append(AllowEntry(host=host, port=port))
    return out


def host_matches(host: str, port: int, allowlist: list[AllowEntry]) -> bool:
    host = host.lower().rstrip(".")
    for entry in allowlist:
        pattern = entry.host.rstrip(".")
        if pattern.startswith("*."):
            matched = host == pattern[2:] or host.endswith("." + pattern[2:])
        else:
            matched = host == pattern
        if not matched:
            continue
        if entry.port is not None:
            if port != entry.port:
                continue
        elif port not in (80, 443):
            continue
        return True
    return False


def _ip_blocked(ip: ipaddress._BaseAddress, *, allow_local: bool) -> bool:
    if allow_local and ip.is_loopback:
        return False
    return bool(
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    )


def _is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]"))
        return True
    except ValueError:
        return False


_BLOCKED_HOSTNAMES = {
    "metadata",
    "metadata.google.internal",
    "instance-data",
    "169.254.169.254",
}


async def resolve_and_authorize(
    host: str,
    port: int,
    allowlist: list[AllowEntry],
    *,
    allow_local: bool | None = None,
    mode: str = "allowlist",
) -> list[str]:
    """校验出口策略 + 解析后拒绝私网/元数据；返回用于直连的 IP 列表（防 DNS rebinding）。

    mode=allowlist 保持旧语义；mode=full 允许任意合法公网域名，但仅限 80/443，
    且仍拒绝直接 IP、保留/内部主机名与解析到私网/回环/元数据的地址。
    """
    host = (host or "").strip().lower().rstrip(".")
    if not host:
        raise ProxyDenied("invalid_host", "empty host")
    if host in _BLOCKED_HOSTNAMES or host.endswith(".localhost") or host.endswith(".internal"):
        raise ProxyDenied("blocked_hostname", host)
    if _is_ip_literal(host):
        raise ProxyDenied("direct_ip", "direct IP addresses are not allowed")
    if mode == "full":
        if port not in (80, 443):
            raise ProxyDenied("port_not_allowed", f"{host}:{port}")
    elif mode == "allowlist":
        if not host_matches(host, port, allowlist):
            raise ProxyDenied("not_allowlisted", f"{host}:{port}")
    else:
        raise ProxyDenied("invalid_mode", str(mode))
    if allow_local is None:
        allow_local = allow_local_enabled()
    loop = asyncio.get_running_loop()
    try:
        infos = await asyncio.wait_for(
            loop.getaddrinfo(host, port, type=socket.SOCK_STREAM),
            timeout=_DNS_TIMEOUT_SECONDS,
        )
    except asyncio.TimeoutError as exc:
        raise ProxyDenied("dns_failed", f"{host}: timeout") from exc
    except Exception as exc:  # noqa: BLE001
        raise ProxyDenied("dns_failed", f"{host}: {type(exc).__name__}") from exc
    addresses: list[str] = []
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except (ValueError, IndexError, TypeError):
            continue
        if _ip_blocked(ip, allow_local=allow_local):
            raise ProxyDenied("private_address", f"{host} resolved to a blocked address")
        addresses.append(str(ip))
    if not addresses:
        raise ProxyDenied("dns_failed", f"{host} resolved to no address")
    return addresses


AuditSink = Callable[[dict[str, Any]], Awaitable[None]]


async def audit_proxy_access(record: dict[str, Any]) -> None:
    """把一次代理访问写成 PluginAudit（只含元数据）。"""
    from src.client import async_session  # noqa: PLC0415
    from src.models import PluginAudit  # noqa: PLC0415

    try:
        async with async_session() as db:
            db.add(
                PluginAudit(
                    tenant_id=record.get("tenant_id"),
                    user_id=record.get("user_id"),
                    profile="build-network",
                    action="proxy_request",
                    target=f"{record.get('host')}:{record.get('port')}"[:255],
                    status=str(record.get("audit_status") or "ok")[:16],
                    detail={
                        "session_id": record.get("session_id"),
                        "mode": record.get("mode"),
                        "method": record.get("method"),
                        "host": record.get("host"),
                        "port": record.get("port"),
                        "status": record.get("status"),
                        "bytes_in": record.get("bytes_in", 0),
                        "bytes_out": record.get("bytes_out", 0),
                        "allowed": record.get("allowed", False),
                        "reason": record.get("reason"),
                    },
                )
            )
            await db.commit()
    except Exception as exc:  # noqa: BLE001 审计失败不能把代理请求本身带崩
        config_logger.warning("build proxy audit write failed: %s", exc)


@dataclass
class _RequestHead:
    method: str
    target: str
    version: str
    headers: list[tuple[str, str]]


async def _read_request_head(reader: asyncio.StreamReader) -> _RequestHead | None:
    try:
        raw = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=20)
    except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError):
        return None
    text = raw.decode("iso-8859-1", "replace")
    lines = text.split("\r\n")
    if not lines:
        return None
    parts = lines[0].split(" ")
    if len(parts) < 3:
        return None
    headers: list[tuple[str, str]] = []
    for line in lines[1:]:
        if not line:
            continue
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        headers.append((key.strip(), value.strip()))
    return _RequestHead(method=parts[0].upper(), target=parts[1], version=parts[2], headers=headers)


def _header(headers: list[tuple[str, str]], name: str) -> str | None:
    low = name.lower()
    for key, value in headers:
        if key.lower() == low:
            return value
    return None


class BuildProxy:
    def __init__(
        self,
        *,
        session_id: str,
        user_id: int,
        tenant_id: int | None,
        allowlist: Iterable[str],
        mode: str = "allowlist",
        allow_local: bool | None = None,
        audit: AuditSink | None = None,
    ) -> None:
        if mode not in ("allowlist", "full"):
            raise ValueError("network mode must be allowlist or full")
        self.session_id = session_id
        self.user_id = int(user_id)
        self.tenant_id = tenant_id
        self.mode = mode
        self.allowlist = parse_allowlist(allowlist)
        self.allow_local = allow_local_enabled() if allow_local is None else bool(allow_local)
        self.audit: AuditSink = audit or audit_proxy_access
        self._server: asyncio.AbstractServer | None = None
        self.port = 0
        self._tasks: set[asyncio.Task] = set()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    async def start(self) -> None:
        if self._server is not None:
            return
        self._server = await asyncio.start_server(self._handle_client, "127.0.0.1", 0)
        sock = self._server.sockets[0]
        self.port = int(sock.getsockname()[1])

    async def stop(self) -> None:
        server = self._server
        self._server = None
        if server is not None:
            server.close()
            try:
                await server.wait_closed()
            except Exception:  # noqa: BLE001
                pass
        for task in list(self._tasks):
            if not task.done():
                task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
            self._tasks.clear()

    async def _audit(
        self,
        *,
        method: str,
        host: str,
        port: int,
        status: int,
        allowed: bool,
        reason: str | None = None,
        bytes_in: int = 0,
        bytes_out: int = 0,
    ) -> None:
        record = {
            "session_id": self.session_id,
            "user_id": self.user_id,
            "tenant_id": self.tenant_id,
            "mode": self.mode,
            "method": method,
            "host": host,
            "port": port,
            "status": status,
            "bytes_in": bytes_in,
            "bytes_out": bytes_out,
            "allowed": allowed,
            "reason": reason,
            "audit_status": "ok" if allowed and status < 500 else ("blocked" if not allowed else "error"),
        }
        try:
            await self.audit(record)
        except Exception as exc:  # noqa: BLE001
            config_logger.warning("build proxy audit callback failed: %s", exc)

    async def _handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._tasks.add(task)
        try:
            head = await _read_request_head(reader)
            if head is None:
                await _send_json_error(writer, 400, "bad proxy request")
                return
            if head.method == "CONNECT":
                await self._handle_connect(head, reader, writer)
            else:
                await self._handle_http(head, reader, writer)
        except Exception as exc:  # noqa: BLE001
            config_logger.warning("build proxy handler error: %s", type(exc).__name__)
            try:
                await _send_json_error(writer, 502, "proxy error")
            except Exception:  # noqa: BLE001
                pass
        finally:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:  # noqa: BLE001
                pass
            if task is not None:
                self._tasks.discard(task)

    async def _authorize(self, host: str, port: int) -> list[str]:
        return await resolve_and_authorize(
            host,
            port,
            self.allowlist,
            allow_local=self.allow_local,
            mode=self.mode,
        )

    async def _dial(self, addresses: list[str], port: int):
        if not addresses:
            raise OSError("connect failed")

        async def attempt(ip: str, delay: float):
            if delay > 0:
                await asyncio.sleep(delay)
            return await asyncio.wait_for(
                asyncio.open_connection(ip, port),
                timeout=_CONNECT_TIMEOUT_SECONDS,
            )

        tasks = [
            asyncio.create_task(attempt(ip, index * _CONNECT_STAGGER_SECONDS))
            for index, ip in enumerate(addresses)
        ]
        pending = set(tasks)
        last_exc: Exception | None = None
        try:
            while pending:
                done, pending = await asyncio.wait(
                    pending, return_when=asyncio.FIRST_COMPLETED
                )
                winner: tuple[asyncio.StreamReader, asyncio.StreamWriter] | None = None
                for task in done:
                    try:
                        reader, writer = task.result()
                    except Exception as exc:  # noqa: BLE001
                        last_exc = exc
                        continue
                    if winner is None:
                        winner = (reader, writer)
                    else:
                        try:
                            writer.close()
                            await writer.wait_closed()
                        except Exception:  # noqa: BLE001
                            pass
                if winner is not None:
                    for task in pending:
                        task.cancel()
                    if pending:
                        await asyncio.gather(*pending, return_exceptions=True)
                    return winner
            raise last_exc or OSError("connect failed")
        except BaseException:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise

    async def _handle_connect(
        self, head: _RequestHead, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        target = head.target
        if ":" in target:
            host, port_text = target.rsplit(":", 1)
            try:
                port = int(port_text)
            except ValueError:
                await _send_json_error(writer, 400, "bad CONNECT port")
                return
        else:
            host, port = target, 443
        try:
            addresses = await self._authorize(host, port)
        except ProxyDenied as exc:
            await self._audit(
                method="CONNECT", host=host, port=port, status=403,
                allowed=False, reason=exc.reason,
            )
            await _send_json_error(writer, 403, f"proxy denied: {exc.reason}")
            return
        try:
            up_reader, up_writer = await self._dial(addresses, port)
        except Exception as exc:  # noqa: BLE001
            await self._audit(
                method="CONNECT", host=host, port=port, status=502,
                allowed=True, reason=type(exc).__name__,
            )
            await _send_json_error(writer, 502, "upstream connect failed")
            return
        writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        await writer.drain()
        counts = {"client_to_up": 0, "up_to_client": 0}

        async def pump(
            src: asyncio.StreamReader, dst: asyncio.StreamWriter, key: str
        ) -> None:
            try:
                while True:
                    chunk = await src.read(65536)
                    if not chunk:
                        return
                    dst.write(chunk)
                    await dst.drain()
                    counts[key] += len(chunk)
            except (ConnectionError, asyncio.CancelledError):
                return

        task_a = asyncio.create_task(pump(reader, up_writer, "client_to_up"))
        task_b = asyncio.create_task(pump(up_reader, writer, "up_to_client"))
        try:
            done, pending = await asyncio.wait(
                {task_a, task_b}, return_when=asyncio.FIRST_COMPLETED
            )
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
        finally:
            for w in (up_writer,):
                try:
                    w.close()
                    await w.wait_closed()
                except Exception:  # noqa: BLE001
                    pass
            await self._audit(
                method="CONNECT", host=host, port=port, status=200,
                allowed=True, bytes_in=counts["client_to_up"],
                bytes_out=counts["up_to_client"],
            )

    async def _handle_http(
        self, head: _RequestHead, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        parsed = urlsplit(head.target)
        if parsed.scheme != "http" or not parsed.hostname:
            await _send_json_error(writer, 400, "only absolute http:// URLs are supported")
            return
        host = parsed.hostname
        port = parsed.port or 80
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"
        try:
            addresses = await self._authorize(host, port)
        except ProxyDenied as exc:
            await self._audit(
                method=head.method, host=host, port=port, status=403,
                allowed=False, reason=exc.reason,
            )
            await _send_json_error(writer, 403, f"proxy denied: {exc.reason}")
            return
        content_length = 0
        cl = _header(head.headers, "content-length")
        if cl and cl.strip().isdigit():
            content_length = int(cl.strip())
        if content_length > 16 * 1024 * 1024:
            await _send_json_error(writer, 413, "request body too large")
            return
        body = b""
        if content_length:
            try:
                body = await asyncio.wait_for(reader.readexactly(content_length), timeout=30)
            except Exception:  # noqa: BLE001
                await _send_json_error(writer, 400, "incomplete request body")
                return
        hop_by_hop = {
            "proxy-connection",
            "proxy-authorization",
            "connection",
            "keep-alive",
            "transfer-encoding",
        }
        sent_headers: list[tuple[str, str]] = []
        has_host = False
        for key, value in head.headers:
            low = key.lower()
            if low in hop_by_hop:
                continue
            if low == "host":
                has_host = True
            sent_headers.append((key, value))
        if not has_host:
            host_value = host if port == 80 else f"{host}:{port}"
            sent_headers.append(("Host", host_value))
        sent_headers.append(("Connection", "close"))
        if content_length and not any(k.lower() == "content-length" for k, _ in head.headers):
            sent_headers.append(("Content-Length", str(content_length)))
        request_lines = [f"{head.method} {path} HTTP/1.1"]
        request_lines.extend(f"{key}: {value}" for key, value in sent_headers)
        raw_request = ("\r\n".join(request_lines) + "\r\n\r\n").encode("iso-8859-1") + body
        try:
            up_reader, up_writer = await self._dial(addresses, port)
        except Exception as exc:  # noqa: BLE001
            await self._audit(
                method=head.method, host=host, port=port, status=502,
                allowed=True, reason=type(exc).__name__,
            )
            await _send_json_error(writer, 502, "upstream connect failed")
            return
        try:
            up_writer.write(raw_request)
            await up_writer.drain()
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = await asyncio.wait_for(up_reader.read(65536), timeout=120)
                if not chunk:
                    break
                chunks.append(chunk)
                total += len(chunk)
                if total > 64 * 1024 * 1024:
                    break
            raw_response = b"".join(chunks)
        except Exception as exc:  # noqa: BLE001
            await self._audit(
                method=head.method, host=host, port=port, status=502,
                allowed=True, reason=type(exc).__name__,
                bytes_in=len(body),
            )
            await _send_json_error(writer, 502, "upstream read failed")
            return
        finally:
            try:
                up_writer.close()
                await up_writer.wait_closed()
            except Exception:  # noqa: BLE001
                pass
        status_code = _response_status(raw_response)
        writer.write(raw_response)
        await writer.drain()
        await self._audit(
            method=head.method,
            host=host,
            port=port,
            status=status_code,
            allowed=True,
            bytes_in=len(body),
            bytes_out=len(raw_response),
        )


def _response_status(raw: bytes) -> int:
    try:
        line = raw.split(b"\r\n", 1)[0].decode("iso-8859-1", "replace")
        parts = line.split(" ", 2)
        if len(parts) >= 2 and parts[1].isdigit():
            return int(parts[1])
    except Exception:  # noqa: BLE001
        pass
    return 502


async def _send_json_error(
    writer: asyncio.StreamWriter, status: int, message: str
) -> None:
    body = json.dumps({"error": {"message": message}}, ensure_ascii=False).encode("utf-8")
    reason = {
        400: "Bad Request",
        403: "Forbidden",
        413: "Payload Too Large",
        502: "Bad Gateway",
    }.get(status, "Error")
    head = (
        f"HTTP/1.1 {status} {reason}\r\n"
        "Content-Type: application/json\r\n"
        "Content-Length: " + str(len(body)) + "\r\n"
        "Connection: close\r\n\r\n"
    ).encode("iso-8859-1")
    try:
        writer.write(head + body)
        await writer.drain()
    except Exception:  # noqa: BLE001
        pass
