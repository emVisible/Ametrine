"""S1-T5: Build 专用 build 绑定、原生工具历史保留、OpenCode Go 显式 degraded。"""

from __future__ import annotations

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from src.build import gateway
from src.build.gateway import GatewayGrant
from src.inference import bindings, providers
from src.inference import controller as inference_controller
from src.inference.bindings import BindingSpec
from src.inference.dto import BindingBody
from src.build import gateway as gateway_module


def test_build_role_exists_but_has_no_env_fallback(monkeypatch):
    assert "build" in bindings.ROLES
    assert "build" not in bindings._SETTINGS_FALLBACK
    monkeypatch.setattr(bindings, "_mode", "local")
    monkeypatch.setattr(bindings, "_snapshot", {"llm": "qwen"})
    monkeypatch.setattr(bindings, "_specs", {})
    with pytest.raises(KeyError):
        bindings.current("build")
    assert bindings.current_spec("build") is None
    # llm 仍保留旧兜底
    assert bindings.current("llm") == "qwen"


def test_snapshot_marks_build_opencode_go_degraded_and_no_from_settings(monkeypatch):
    spec = BindingSpec(
        role="build",
        model="glm-5.3",
        model_name="glm-5.3",
        provider_id=23,
        provider_name="OpenCode Go",
        provider_kind="opencode_go",
        base_url=providers.OPENCODE_GO_BASE_URL,
    )
    monkeypatch.setattr(bindings, "_mode", "local")
    monkeypatch.setattr(bindings, "_snapshot", {"build": "glm-5.3"})
    monkeypatch.setattr(bindings, "_names", {"build": "glm-5.3"})
    monkeypatch.setattr(bindings, "_specs", {"build": spec})
    snap = bindings.snapshot()
    by_role = {item["role"]: item for item in snap["roles"]}
    assert set(by_role) >= {"llm", "embedding", "rerank", "build"}
    build_row = by_role["build"]
    assert build_row["degraded"] is True
    assert "OpenCode Go" in build_row["degraded_reason"]
    assert build_row["from_settings"] is False
    # 未绑定的 build 不会被误标成来自 .env
    monkeypatch.setattr(bindings, "_snapshot", {})
    monkeypatch.setattr(bindings, "_names", {})
    monkeypatch.setattr(bindings, "_specs", {})
    build_unbound = {item["role"]: item for item in bindings.snapshot()["roles"]}["build"]
    assert build_unbound["model_uid"] == ""
    assert build_unbound["from_settings"] is False
    assert build_unbound["degraded"] is False


def test_gateway_resolve_build_spec_does_not_fallback_to_llm(monkeypatch):
    llm = BindingSpec(role="llm", model="chat-model", provider_kind="openai_compatible")

    def fake_current_spec(role):
        return llm if role == "llm" else None

    monkeypatch.setattr(bindings, "current_spec", fake_current_spec)
    spec, error = gateway._resolve_build_spec()
    assert spec is None
    assert error is not None
    assert error.status_code == 503
    body = json.loads(error.body)
    assert "build" in body["error"]["message"]
    assert "不会自动回退" in body["error"]["message"]

    disabled = BindingSpec(
        role="build",
        model="m",
        provider_name="P",
        provider_kind="openai_compatible",
        provider_enabled=False,
    )
    monkeypatch.setattr(bindings, "current_spec", lambda role: disabled if role == "build" else llm)
    spec2, error2 = gateway._resolve_build_spec()
    assert spec2 is None and error2.status_code == 503


def test_put_binding_requires_explicit_ack_for_build_opencode_go(monkeypatch):
    provider = SimpleNamespace(
        id=23,
        name="OpenCode Go",
        kind="opencode_go",
        base_url=providers.OPENCODE_GO_BASE_URL,
        extra={},
        credential_ciphertext=None,
        credential_nonce=None,
        credential_key_version=1,
    )

    async def fake_get_provider(db, pid):
        return provider

    captured: dict = {}

    async def fake_set_binding(db, role, model, model_name="", **kwargs):
        captured.update({"role": role, "model": model, **kwargs})
        return {"build": model}

    monkeypatch.setattr(inference_controller.providers, "get_provider_row", fake_get_provider)
    monkeypatch.setattr(bindings, "current_mode", lambda: "remote")
    monkeypatch.setattr(bindings, "set_binding", fake_set_binding)
    monkeypatch.setattr(bindings, "snapshot", lambda: {"roles": []})

    user = SimpleNamespace(id=1, role_id=3, tenant_id=1)
    body = BindingBody(provider_id=23, model="glm-5.3", model_name="glm-5.3")
    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            inference_controller.put_binding("build", body, db=None, current_user=user)
        )
    assert exc.value.status_code == 422
    assert "OpenCode Go" in str(exc.value.detail)
    assert captured == {}

    body_ack = BindingBody(
        provider_id=23,
        model="glm-5.3",
        model_name="glm-5.3",
        acknowledge_degraded=True,
    )
    result = asyncio.run(
        inference_controller.put_binding("build", body_ack, db=None, current_user=user)
    )
    assert captured["role"] == "build" and captured["model"] == "glm-5.3"
    assert captured["provider_id"] == 23
    assert result == {"roles": []}


def test_upstream_payload_preserves_native_tool_calls_and_tool_roles():
    spec = BindingSpec(
        role="build",
        model="native-model",
        provider_id=2,
        provider_name="Native",
        provider_kind="openai_compatible",
        base_url="https://api.example.com/v1",
    )
    messages = [
        {"role": "user", "content": "do it"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "bash", "arguments": "{\"command\":\"ls\"}"},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "call_1", "content": [{"type": "text", "text": "a.txt"}]},
        {"role": "assistant", "content": "done"},
    ]
    body = {
        "model": "ametrine-build",
        "messages": messages,
        "tools": [{"type": "function", "function": {"name": "bash"}}],
        "tool_choice": "auto",
        "stream": False,
    }
    payload = gateway._upstream_payload(body, spec)
    assert payload["model"] == "native-model"
    assert payload["messages"] == messages
    assert payload["messages"][1]["tool_calls"][0]["function"]["name"] == "bash"
    assert payload["messages"][2]["role"] == "tool"
    assert payload["tools"] == body["tools"]


class _FakeNativeUpstream:
    def __init__(self) -> None:
        self.requests: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                return

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                outer.requests.append(body)
                resp = {
                    "id": "chatcmpl-native",
                    "object": "chat.completion",
                    "model": body.get("model"),
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": "ok"},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7},
                }
                raw = json.dumps(resp).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class _Request:
    def __init__(self, body: dict, token: str = "grant-token") -> None:
        self.headers = {"authorization": f"Bearer {token}"}
        self._body = body

    async def json(self):
        return self._body


def test_gateway_five_step_native_tool_loop_preserves_history(monkeypatch):
    upstream = _FakeNativeUpstream()
    spec = BindingSpec(
        role="build",
        model="native-model",
        provider_id=2,
        provider_name="Native",
        provider_kind="openai_compatible",
        base_url="https://api.example.com/v1",
    )

    async def noop_usage(*args, **kwargs):
        return None

    async def fake_headers(spec_arg, grant):
        return f"http://127.0.0.1:{upstream.port}/v1", {"Authorization": "Bearer upstream"}

    async def fake_authorize(user_id, **_kw):
        return SimpleNamespace(id=user_id, role_id=3, is_active=True), None

    monkeypatch.setattr(gateway, "grant_for", lambda token: GatewayGrant(token=token, user_id=7, tenant_id=1, session_id="s1"))
    monkeypatch.setattr(gateway, "_authorize_user", fake_authorize)
    monkeypatch.setattr(gateway, "_resolve_build_spec", lambda: (spec, None))
    monkeypatch.setattr(gateway, "_upstream_headers", fake_headers)
    monkeypatch.setattr(gateway, "_usage_record", noop_usage)
    monkeypatch.setattr(gateway, "gateway_gate_acquire", lambda user: None)
    monkeypatch.setattr(gateway, "gateway_gate_release", lambda user: None)

    messages = [{"role": "user", "content": "run a 5 step tool loop"}]
    steps_seen: list[list[dict]] = []

    async def run():
        for step in range(5):
            sent_snapshot = [dict(msg) for msg in messages]
            response = await gateway.chat_completions(
                _Request(
                    {
                        "model": "ametrine-build",
                        "messages": sent_snapshot,
                        "tools": [{"type": "function", "function": {"name": "bash"}}],
                        "stream": False,
                    }
                )
            )
            assert response.status_code == 200
            steps_seen.append(sent_snapshot)
            if step < 4:
                call_id = f"call_{step}"
                messages.append(
                    {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": call_id,
                                "type": "function",
                                "function": {
                                    "name": "bash",
                                    "arguments": json.dumps({"command": f"echo {step}"}),
                                },
                            }
                        ],
                    }
                )
                messages.append(
                    {"role": "tool", "tool_call_id": call_id, "content": f"result {step}"}
                )

    asyncio.run(run())
    try:
        assert len(upstream.requests) == 5
        for index, payload in enumerate(upstream.requests):
            assert payload["model"] == "native-model"
            assert payload["messages"] == steps_seen[index]
            if index >= 1:
                assistant_calls = [
                    msg for msg in payload["messages"] if msg.get("role") == "assistant"
                ]
                tool_msgs = [
                    msg for msg in payload["messages"] if msg.get("role") == "tool"
                ]
                assert assistant_calls[0]["tool_calls"][0]["id"] == "call_0"
                assert len(tool_msgs) == index
        # 最后一步请求必须保留全部 4 组原生 tool_calls/tool 往返
        final_messages = upstream.requests[-1]["messages"]
        assert sum(1 for m in final_messages if m.get("role") == "tool") == 4
        assert (
            sum(1 for m in final_messages if m.get("tool_calls"))
            == 4
        )
    finally:
        upstream.close()


def test_gateway_chat_returns_503_when_build_unbound(monkeypatch):
    monkeypatch.setattr(gateway, "grant_for", lambda token: GatewayGrant(token=token, user_id=7, tenant_id=1, session_id="s1"))
    monkeypatch.setattr(gateway, "_authorize_user", lambda uid, **_kw: _async_pair(SimpleNamespace(id=uid, role_id=3, is_active=True), None))
    monkeypatch.setattr(bindings, "current_spec", lambda role: None)

    response = asyncio.run(
        gateway.chat_completions(_Request({"messages": [{"role": "user", "content": "hi"}]}))
    )
    assert response.status_code == 503
    assert "build" in response.body.decode("utf-8")


async def _async_pair(a, b):
    return a, b
