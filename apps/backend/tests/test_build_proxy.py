"""S1-T3: 每会话回环出网代理、SSRF 拒绝、审计与网络能力重启。"""

from __future__ import annotations

import asyncio
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import httpx
import pytest

from src.build import controller as build_controller
from src.build import dsh as dsh_module, proxy as proxy_module
from src.build.gateway import GatewayGrant
from src.models import PluginAudit


class _Upstream:
    def __init__(self) -> None:
        self.requests: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                return

            def _handle(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                outer.requests.append(
                    {
                        "method": self.command,
                        "path": self.path,
                        "headers": {k.lower(): v for k, v in self.headers.items()},
                        "body": body.decode("utf-8", "replace"),
                    }
                )
                raw = json.dumps({"ok": True, "path": self.path}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(raw)

            do_GET = _handle
            do_POST = _handle

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def test_allowlist_matching_ports_and_wildcards():
    entries = proxy_module.parse_allowlist(
        ["registry.npmjs.org", "*.github.com:443", "example.com:8443"]
    )
    assert proxy_module.host_matches("registry.npmjs.org", 443, entries)
    assert proxy_module.host_matches("registry.npmjs.org", 80, entries)
    # 裸主机只允许标准端口，不能偷偷扩到任意端口
    assert not proxy_module.host_matches("registry.npmjs.org", 8080, entries)
    assert proxy_module.host_matches("api.github.com", 443, entries)
    assert not proxy_module.host_matches("api.github.com", 8443, entries)
    assert proxy_module.host_matches("github.com", 443, entries)
    assert proxy_module.host_matches("example.com", 8443, entries)
    assert not proxy_module.host_matches("example.com", 443, entries)
    assert not proxy_module.host_matches("evil-example.com", 443, entries)


def test_resolve_and_authorize_blocks_direct_ip_private_metadata(monkeypatch):
    def fake_getaddrinfo(host, port, *args, **kwargs):
        if host == "public.test":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]
        if host == "private.test":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", port))]
        raise OSError("no dns")

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    allow = proxy_module.parse_allowlist(
        ["public.test", "private.test", "1.1.1.1", "metadata.google.internal"]
    )

    async def run():
        # 直接 IP 即使写了 allowlist 也拒绝
        with pytest.raises(proxy_module.ProxyDenied) as exc:
            await proxy_module.resolve_and_authorize("1.1.1.1", 443, allow, allow_local=False)
        assert exc.value.reason == "direct_ip"

        with pytest.raises(proxy_module.ProxyDenied) as exc:
            await proxy_module.resolve_and_authorize("metadata.google.internal", 443, allow, allow_local=False)
        assert exc.value.reason == "blocked_hostname"

        # 未列域名
        with pytest.raises(proxy_module.ProxyDenied) as exc:
            await proxy_module.resolve_and_authorize("other.test", 443, allow, allow_local=False)
        assert exc.value.reason == "not_allowlisted"

        # 解析到私网
        with pytest.raises(proxy_module.ProxyDenied) as exc:
            await proxy_module.resolve_and_authorize("private.test", 443, allow, allow_local=False)
        assert exc.value.reason == "private_address"

        assert await proxy_module.resolve_and_authorize(
            "public.test", 443, allow, allow_local=False
        ) == ["93.184.216.34"]

    asyncio.run(run())


def test_proxy_allows_allowlisted_host_and_audits_metadata():
    upstream = _Upstream()
    records: list[dict] = []

    async def audit(record: dict) -> None:
        records.append(record)

    async def run():
        proxy = proxy_module.BuildProxy(
            session_id="s1",
            user_id=7,
            tenant_id=1,
            allowlist=[f"localhost:{upstream.port}"],
            allow_local=True,
            audit=audit,
        )
        await proxy.start()
        try:
            async with httpx.AsyncClient(
                proxy=proxy.url, trust_env=False, timeout=10.0
            ) as client:
                resp = await client.post(
                    f"http://localhost:{upstream.port}/hello",
                    content=b"payload-secret-body",
                    headers={"X-Test": "yes"},
                )
            assert resp.status_code == 200
            assert resp.json()["ok"] is True
            assert upstream.requests[-1]["path"] == "/hello"
            assert upstream.requests[-1]["body"] == "payload-secret-body"
            assert upstream.requests[-1]["headers"]["host"] == f"localhost:{upstream.port}"

            # CONNECT 隧道（用明文 HTTP 上游验证双向管道）
            reader, writer = await asyncio.open_connection("127.0.0.1", proxy.port)
            writer.write(
                f"CONNECT localhost:{upstream.port} HTTP/1.1\r\n"
                f"Host: localhost:{upstream.port}\r\n\r\n".encode()
            )
            await writer.drain()
            status_line = await reader.readline()
            assert status_line.startswith(b"HTTP/1.1 200")
            while True:
                line = await reader.readline()
                if line in (b"\r\n", b"\n", b""):
                    break
            writer.write(b"GET /tunneled HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n")
            await writer.drain()
            data = await asyncio.wait_for(reader.read(), timeout=5)
            assert b"tunneled" in data
            writer.close()
            await writer.wait_closed()
            # 等代理完成隧道审计
            for _ in range(50):
                if any(r["method"] == "CONNECT" for r in records):
                    break
                await asyncio.sleep(0.02)

            # 未列域名 / 直接 IP 拒绝
            async with httpx.AsyncClient(
                proxy=proxy.url, trust_env=False, timeout=10.0
            ) as client:
                denied_host = await client.get("http://example.invalid/x")
                denied_ip = await client.get(f"http://127.0.0.1:{upstream.port}/x")
            assert denied_host.status_code == 403
            assert denied_ip.status_code == 403
        finally:
            await proxy.stop()

    asyncio.run(run())
    ok_records = [r for r in records if r["allowed"] and r["method"] == "POST"]
    assert ok_records and ok_records[0]["host"] == "localhost"
    assert ok_records[0]["mode"] == "allowlist"
    assert ok_records[0]["status"] == 200
    assert ok_records[0]["bytes_in"] > 0 and ok_records[0]["bytes_out"] > 0
    # 审计只记元数据，不出现响应正文/请求正文/头
    assert "payload-secret-body" not in json.dumps(records, ensure_ascii=False)
    assert "x-test" not in json.dumps(records, ensure_ascii=False).lower()
    assert any(r["method"] == "CONNECT" and r["allowed"] for r in records)
    assert any(
        not r["allowed"] and r["reason"] == "not_allowlisted" for r in records
    )
    assert any(not r["allowed"] and r["reason"] == "direct_ip" for r in records)
    upstream.close()


def test_proxy_rejects_loopback_resolution_without_test_flag():
    upstream = _Upstream()
    records: list[dict] = []

    async def audit(record: dict) -> None:
        records.append(record)

    async def run():
        proxy = proxy_module.BuildProxy(
            session_id="s1",
            user_id=7,
            tenant_id=1,
            allowlist=[f"localhost:{upstream.port}"],
            allow_local=False,
            audit=audit,
        )
        await proxy.start()
        try:
            async with httpx.AsyncClient(
                proxy=proxy.url, trust_env=False, timeout=10.0
            ) as client:
                resp = await client.get(f"http://localhost:{upstream.port}/x")
            assert resp.status_code == 403
        finally:
            await proxy.stop()

    asyncio.run(run())
    assert records and not records[0]["allowed"]
    assert records[0]["reason"] == "private_address"
    assert upstream.requests == []
    upstream.close()


def test_full_mode_allows_any_public_host_on_standard_ports_only(monkeypatch):
    def fake_getaddrinfo(host, port, *args, **kwargs):
        if host == "public.test":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]
        if host == "private.test":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", port))]
        raise OSError("no dns")

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)

    async def run():
        allow = proxy_module.parse_allowlist([])
        assert await proxy_module.resolve_and_authorize(
            "public.test", 443, allow, allow_local=False, mode="full"
        ) == ["93.184.216.34"]
        assert await proxy_module.resolve_and_authorize(
            "public.test", 80, allow, allow_local=False, mode="full"
        ) == ["93.184.216.34"]

        with pytest.raises(proxy_module.ProxyDenied) as exc:
            await proxy_module.resolve_and_authorize(
                "public.test", 8080, allow, allow_local=False, mode="full"
            )
        assert exc.value.reason == "port_not_allowed"

        with pytest.raises(proxy_module.ProxyDenied) as exc:
            await proxy_module.resolve_and_authorize(
                "1.1.1.1", 443, allow, allow_local=False, mode="full"
            )
        assert exc.value.reason == "direct_ip"

        with pytest.raises(proxy_module.ProxyDenied) as exc:
            await proxy_module.resolve_and_authorize(
                "metadata.google.internal", 443, allow, allow_local=False, mode="full"
            )
        assert exc.value.reason == "blocked_hostname"

        with pytest.raises(proxy_module.ProxyDenied) as exc:
            await proxy_module.resolve_and_authorize(
                "private.test", 443, allow, allow_local=False, mode="full"
            )
        assert exc.value.reason == "private_address"

        with pytest.raises(proxy_module.ProxyDenied) as exc:
            await proxy_module.resolve_and_authorize(
                "example.invalid", 443, allow, allow_local=False, mode="full"
            )
        assert exc.value.reason == "dns_failed"

    asyncio.run(run())
    with pytest.raises(ValueError):
        proxy_module.BuildProxy(
            session_id="s1", user_id=7, tenant_id=1, allowlist=[], mode="raw"
        )


def test_proxy_dial_races_addresses_and_times_out(monkeypatch):
    class _Writer:
        def __init__(self, name: str):
            self.name = name
            self.closed = False

        def close(self):
            self.closed = True

        async def wait_closed(self):
            return None

    async def run():
        proxy = proxy_module.BuildProxy(
            session_id="s1", user_id=7, tenant_id=1, allowlist=[], mode="full"
        )
        calls: list[str] = []

        async def fake_open(host, port):
            calls.append(host)
            if host == "10.255.255.1":
                await asyncio.Event().wait()
            await asyncio.sleep(0.01)
            return object(), _Writer(host)

        monkeypatch.setattr(proxy_module.asyncio, "open_connection", fake_open)
        reader, writer = await asyncio.wait_for(
            proxy._dial(["10.255.255.1", "93.184.216.34"], 443), timeout=1.0
        )
        assert writer.name == "93.184.216.34"
        assert calls == ["10.255.255.1", "93.184.216.34"]

        async def slow_open(host, port):
            await asyncio.Event().wait()

        monkeypatch.setattr(proxy_module.asyncio, "open_connection", slow_open)
        monkeypatch.setattr(proxy_module, "_CONNECT_TIMEOUT_SECONDS", 0.05)
        with pytest.raises((TimeoutError, OSError)):
            await proxy._dial(["93.184.216.34"], 443)

    asyncio.run(run())


def test_proxy_audit_writes_plugin_audit_row(monkeypatch):
    captured: list = []

    class _Db:
        def add(self, row):
            captured.append(row)

        async def commit(self):
            return None

    class _Ctx:
        async def __aenter__(self):
            return _Db()

        async def __aexit__(self, *args):
            return False

    monkeypatch.setattr("src.client.async_session", lambda: _Ctx())
    record = {
        "session_id": "s1",
        "user_id": 7,
        "tenant_id": 1,
        "method": "GET",
        "host": "registry.npmjs.org",
        "port": 443,
        "status": 200,
        "bytes_in": 10,
        "bytes_out": 20,
        "allowed": True,
        "reason": None,
        "audit_status": "ok",
    }
    asyncio.run(proxy_module.audit_proxy_access(record))
    assert len(captured) == 1
    row = captured[0]
    assert isinstance(row, PluginAudit)
    assert row.profile == "build-network"
    assert row.action == "proxy_request"
    assert row.target == "registry.npmjs.org:443"
    assert row.detail["bytes_in"] == 10 and row.detail["bytes_out"] == 20
    assert "body" not in row.detail


def test_runtime_env_points_proxy_or_clears_host_proxy(monkeypatch, tmp_path):
    monkeypatch.setattr(dsh_module.lock, "user_build_home", lambda uid: tmp_path / "home" / f"u{uid}")
    monkeypatch.setattr(dsh_module.lock, "user_tmp", lambda uid: tmp_path / "tmp" / f"u{uid}")
    monkeypatch.setattr(dsh_module.lock, "user_dsh_home", lambda uid: tmp_path / "dsh" / f"u{uid}")
    monkeypatch.setenv("HTTP_PROXY", "http://host-proxy:9999")
    grant = GatewayGrant(token="t", user_id=7, tenant_id=1, session_id="s1")
    supervisor = dsh_module.EngineSupervisor()
    env = supervisor._runtime_env(grant, None, None, "http://127.0.0.1:4321")
    assert env["HTTP_PROXY"] == env["HTTPS_PROXY"] == "http://127.0.0.1:4321"
    assert env["ALL_PROXY"] == env["all_proxy"] == "http://127.0.0.1:4321"
    assert env["NODE_USE_ENV_PROXY"] == "1"
    assert env["NO_PROXY"].startswith("localhost")
    assert "[::1]" in env["NO_PROXY"]
    plain = supervisor._runtime_env(grant, None, None)
    assert "HTTP_PROXY" not in plain
    assert "HTTPS_PROXY" not in plain
    assert "ALL_PROXY" not in plain
    assert "NODE_USE_ENV_PROXY" not in plain


def test_restart_workspace_sessions_stops_proxy_and_runtime(monkeypatch):
    flags = {"killed": False, "stopped": False}

    class _Runtime:
        async def kill(self):
            flags["killed"] = True

    class _Proxy:
        async def stop(self):
            flags["stopped"] = True

    class _Service:
        def __init__(self, db):
            pass

        async def cancel_interactions(self, *args, **kwargs):
            return None

        async def finish_run(self, *args, **kwargs):
            return None

        async def append_event(self, *args, **kwargs):
            return None

    class _Ctx:
        async def __aenter__(self):
            return object()

        async def __aexit__(self, *args):
            return False

    monkeypatch.setattr(dsh_module, "async_session", lambda: _Ctx())
    monkeypatch.setattr(dsh_module, "BuildService", _Service)
    supervisor = dsh_module.EngineSupervisor()
    entry = SimpleNamespace(
        session_id="11111111-1111-1111-1111-111111111111",
        workspace_id="ws-1",
        runtime=_Runtime(),
        proxy=_Proxy(),
        run_id=None,
        monitor_task=None,
        idle_task=None,
        closing=False,
    )
    supervisor._entries[entry.session_id] = entry
    assert asyncio.run(supervisor.restart_workspace_sessions("ws-1")) == 1
    assert flags == {"killed": True, "stopped": True}


def test_workspace_capability_patch_requires_confirm_and_restarts(monkeypatch):
    class _Service:
        def __init__(self):
            self.called = None

        async def update_workspace(self, user, workspace_id, *, name=None, capabilities_raw=None, archived=None, confirm=False):
            self.called = (workspace_id, capabilities_raw, confirm)
            return SimpleNamespace(id=workspace_id)

        @staticmethod
        def serialize_workspace(row):
            return {"id": str(row.id), "capabilities": {"network": {"mode": "off", "hosts": []}}}

    class _Supervisor:
        restarted: list[str] = []

        async def restart_workspace_sessions(self, workspace_id):
            self.restarted.append(workspace_id)
            return 3

    service = _Service()
    supervisor = _Supervisor()
    body = build_controller.WorkspacePatchIn(
        capabilities={
            "network": {"mode": "allowlist", "hosts": ["registry.npmjs.org"]},
            "write": True,
        },
        confirm=True,
    )
    result = asyncio.run(
        build_controller.build_workspace_patch(
            "ws-1",
            body,
            user=SimpleNamespace(id=1, role_id=1, tenant_id=1),
            service=service,
            supervisor=supervisor,
        )
    )
    assert service.called == (
        "ws-1",
        body.capabilities,
        True,
    )
    assert supervisor.restarted == ["ws-1"]
    assert result["restarted_sessions"] == 3
