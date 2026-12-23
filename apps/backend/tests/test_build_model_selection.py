"""S1-T6: model metadata, overlay, per-session model/effort and gateway fallback."""

from __future__ import annotations

import asyncio
import json
import threading
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest
import httpx
from fastapi import HTTPException
from fastapi.responses import StreamingResponse

from src.build import build_models, gateway
from src.build.dsh import EngineSupervisor
from src.build.gateway import GatewayGrant
from src.build.service import BuildService
from src.inference import bindings, providers
from src.inference.bindings import BindingSpec
from src.inference import controller as inference_controller


class _UpstreamServer:
    def __init__(self, respond) -> None:
        self.requests = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                return

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                payload = json.loads(raw or b"{}")
                outer.requests.append(payload)
                status, body_payload, content_type = respond(payload)
                if isinstance(body_payload, (dict, list)):
                    body = json.dumps(body_payload).encode()
                else:
                    body = str(body_payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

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


async def _async_value(value):
    return value


def _target(
    spec: BindingSpec,
    provider_id: int,
    provider_name: str,
    model: str,
    *,
    is_primary: bool = True,
    overrides: dict | None = None,
) -> build_models.BuildTarget:
    variant = replace(
        spec,
        provider_id=provider_id,
        provider_name=provider_name,
        model=model,
    )
    return build_models.BuildTarget(
        spec=variant,
        model=model,
        metadata=build_models.metadata_for_spec(variant, model, overrides=overrides),
        degraded=False,
        degraded_reason="",
        is_primary=is_primary,
        provider_id=provider_id,
        provider_name=provider_name,
        provider_kind=variant.provider_kind,
    )


def test_metadata_reads_provider_config_params_and_discovery():
    discovered = providers.extract_model_metadata(
        {
            "id": "m1",
            "context_length": 200000,
            "max_output_tokens": 16000,
            "supports_vision": True,
            "supports_reasoning": True,
            "capabilities": {"tools": True},
            "unrelated": "ignored",
        }
    )
    assert discovered["context_length"] == 200000
    assert discovered["max_output_tokens"] == 16000
    assert "unrelated" not in discovered

    spec = BindingSpec(
        role="build",
        model="m1",
        provider_kind="openai_compatible",
        params={
            "context_window": 65536,
            "max_tokens": 8192,
            "reasoning": True,
            "model_info": {"m1": {"context_window": 131000}},
        },
        extra={"model_info": {"m1": discovered}},
    )
    meta = build_models.metadata_for_spec(spec, "m1")
    assert meta["context_window"] == 131000
    assert meta["max_tokens"] == 8192
    assert meta["vision"] is True
    assert meta["reasoning"] is True

    override = build_models.metadata_for_spec(
        spec, "m1", overrides={"max_tokens": 4096}
    )
    assert override["max_tokens"] == 4096

    opencode = replace(
        spec, provider_kind="opencode_go", base_url=providers.OPENCODE_GO_BASE_URL
    )
    assert build_models.metadata_for_spec(opencode, "m1")["native_tools"] is False


def test_metadata_reads_nested_limit_from_model_discovery():
    discovered = providers.extract_model_metadata(
        {
            "id": "subq-savant-1.4-free",
            "limit": {"context": 4194304, "output": 4194304},
            "capabilities": {
                "tools": {"supported": True},
                "reasoning": {"supported": True},
            },
        }
    )
    assert discovered["context_window"] == 4194304
    assert discovered["max_tokens"] == 4194304
    models, info = providers._parse_opencode_go_entries(
        {
            "data": [
                {
                    "id": "deepseek-v4.1-flash",
                    "type": "chat",
                    "limit": {"context": 1000000, "output": 384000},
                }
            ]
        }
    )
    assert models == ["deepseek-v4.1-flash"]
    assert info["deepseek-v4.1-flash"]["context_window"] == 1000000
    assert info["deepseek-v4.1-flash"]["max_tokens"] == 384000


def test_metadata_reads_nested_capabilities_supported_flags():
    discovered = providers.extract_model_metadata(
        {
            "id": "m1",
            "capabilities": {
                "tools": {"supported": True},
                "reasoning": {"supported": True, "effort": ["low", "high"]},
                "vision": {"supported": False},
            },
        }
    )
    spec = BindingSpec(
        role="build",
        model="m1",
        provider_kind="openai_compatible",
        extra={"model_info": {"m1": discovered}},
    )
    meta = build_models.metadata_for_spec(spec, "m1")
    assert meta["native_tools"] is True
    assert meta["reasoning"] is True
    assert meta["vision"] is False

    opencode = replace(
        spec, provider_kind="opencode_go", base_url=providers.OPENCODE_GO_BASE_URL
    )
    opencode_meta = build_models.metadata_for_spec(opencode, "m1")
    assert opencode_meta["reasoning"] is True
    # OpenCode Go 走兼容层（先原生、400 后文字降级），元数据保守标记为非原生工具
    assert opencode_meta["native_tools"] is False


def test_reset_idle_runtimes_skips_busy_and_closing(monkeypatch):
    from src.build.dsh import EngineSupervisor

    supervisor = EngineSupervisor()
    calls: list[str] = []

    async def fake_reset(session_id):
        calls.append(session_id)
        return True

    monkeypatch.setattr(supervisor, "reset_session_runtime", fake_reset)
    supervisor._entries = {
        "idle": SimpleNamespace(closing=False, run_id=None),
        "busy": SimpleNamespace(closing=False, run_id="run-1"),
        "closing": SimpleNamespace(closing=True, run_id=None),
    }
    assert asyncio.run(supervisor.reset_idle_runtimes()) == 1
    assert calls == ["idle"]


def test_metadata_defaults_are_configurable_not_hardcoded(monkeypatch):
    monkeypatch.delenv("AMETRINE_BUILD_DEFAULT_CONTEXT_WINDOW", raising=False)
    monkeypatch.delenv("AMETRINE_BUILD_DEFAULT_MAX_TOKENS", raising=False)
    defaults = build_models.metadata_from_layers([])
    assert defaults["context_window"] == 32768
    assert defaults["max_tokens"] == 4096
    assert defaults["context_window"] != 131072
    assert defaults["max_tokens"] != 8192

    monkeypatch.setenv("AMETRINE_BUILD_DEFAULT_CONTEXT_WINDOW", "64000")
    monkeypatch.setenv("AMETRINE_BUILD_DEFAULT_MAX_TOKENS", "5000")
    tuned = build_models.metadata_from_layers([])
    assert tuned["context_window"] == 64000
    assert tuned["max_tokens"] == 5000


def test_overlay_model_row_uses_selected_model_metadata(tmp_path, monkeypatch):
    spec = BindingSpec(
        role="build",
        model="big-model",
        model_name="Big Model",
        provider_kind="openai_compatible",
        params={
            "context_window": 200000,
            "max_tokens": 16000,
            "vision": True,
            "reasoning": False,
        },
    )
    target = build_models.primary_target(spec)
    row = build_models.overlay_model_config(spec, target)
    assert row["id"] == "big-model"
    assert row["context_window"] == 200000
    assert row["max_tokens"] == 16000
    assert row["vision"] is True
    assert row["reasoning"] is False

    overlay = tmp_path / "overlay.yml"
    EngineSupervisor()._write_overlay(
        overlay, kind="build", control=False, model_row=row
    )
    text = overlay.read_text(encoding="utf-8")
    assert "id: big-model" in text
    assert "contextWindow: 200000" in text
    assert "maxTokens: 16000" in text
    assert "reasoning: false" in text
    assert "input: [text, image]" in text
    assert "131072" not in text
    assert "maxTokens: 8192" not in text

    monkeypatch.setattr(bindings, "current_spec", lambda role: None)
    default_overlay = tmp_path / "default.yml"
    EngineSupervisor()._write_overlay(default_overlay, kind="build", control=False)
    default_text = default_overlay.read_text(encoding="utf-8")
    assert "contextWindow: 32768" in default_text
    assert "maxTokens: 4096" in default_text
    assert "131072" not in default_text
    assert "maxTokens: 8192" not in default_text


def test_fallback_config_session_model_selection_and_effort_sentinels(monkeypatch):
    spec = BindingSpec(
        role="build",
        model="primary",
        provider_id=3,
        provider_name="P1",
        provider_kind="openai_compatible",
        params={
            "fallback": [
                "fb-1",
                {"model": "fb-2", "context_window": 64000},
            ]
        },
    )
    candidates = asyncio.run(build_models.candidates_for_spec(None, spec))
    assert [item.model for item in candidates] == ["primary", "fb-1", "fb-2"]
    assert candidates[2].metadata["context_window"] == 64000

    selected, chain = build_models.select_chain(candidates, "fb-1", max_fallbacks=1)
    assert selected.model == "fb-1"
    assert [item.model for item in chain] == ["fb-1", "primary"]

    chosen = asyncio.run(
        build_models.resolve_chain_with_meta(
            None, spec, {"reasoning_effort": "High"}, "fb-2"
        )
    )
    assert chosen.selected.model == "fb-2"
    assert chosen.reasoning_effort == "high"
    assert [item.model for item in chosen.chain] == ["fb-2", "primary", "fb-1"]

    none_effort = asyncio.run(
        build_models.resolve_chain_with_meta(None, spec, {}, None)
    )
    assert none_effort.reasoning_effort is None
    cleared = asyncio.run(
        build_models.resolve_chain_with_meta(
            None, spec, {"reasoning_effort": ""}, None
        )
    )
    assert cleared.reasoning_effort == ""

    monkeypatch.setattr(bindings, "current_spec", lambda role: spec)
    listed = asyncio.run(build_models.list_build_models(None))
    assert listed["bound"] is True
    assert [item["id"] for item in listed["models"]] == ["primary", "fb-1", "fb-2"]
    assert listed["models"][2]["metadata"]["context_window"] == 64000
    assert listed["efforts"] == ["", "minimal", "low", "medium", "high"]


def test_fallback_entry_can_reference_another_provider():
    spec = BindingSpec(
        role="build",
        model="primary",
        provider_id=3,
        provider_name="P1",
        provider_kind="openai_compatible",
        params={"fallback": [{"provider_id": 9, "model": "other"}]},
    )
    row = SimpleNamespace(
        id=9,
        name="P2",
        kind="openai_compatible",
        base_url="https://b.example/v1",
        extra={"model_info": {"other": {"context_window": 128000}}},
        enabled=True,
        credential_key_version=1,
        credential_ciphertext=None,
        credential_nonce=None,
    )

    class _Db:
        async def get(self, model, pk):
            return row if pk == 9 else None

    candidates = asyncio.run(build_models.candidates_for_spec(_Db(), spec))
    assert [item.model for item in candidates] == ["primary", "other"]
    fallback = candidates[1]
    assert fallback.provider_id == 9
    assert fallback.provider_name == "P2"
    assert fallback.metadata["context_window"] == 128000


def test_session_update_persists_model_and_effort_with_validation(monkeypatch):
    row = SimpleNamespace(
        id="11111111-1111-1111-1111-111111111111",
        user_id=7,
        title="s",
        kind="build",
        preset="standard",
        status="idle",
        model="primary",
        meta={},
        updated_at=None,
        workspace_id="22222222-2222-2222-2222-222222222222",
        created_at=None,
    )

    class _Db:
        async def get(self, model, pk):
            return row

        async def commit(self):
            return None

        async def refresh(self, obj):
            return None

    info = {
        "bound": True,
        "models": [{"id": "primary"}, {"id": "fb"}],
        "efforts": ["", "minimal", "low", "medium", "high"],
    }
    monkeypatch.setattr(
        build_models, "list_build_models", lambda db: _async_value(info)
    )
    service = BuildService(_Db())
    user = SimpleNamespace(id=7, tenant_id=1)

    updated, changed = asyncio.run(
        service.update_session_model(
            user,
            row.id,
            model="fb",
            reasoning_effort="High",
        )
    )
    assert changed is True
    assert updated.model == "fb"
    assert updated.meta["reasoning_effort"] == "high"

    cleared, changed2 = asyncio.run(
        service.update_session_model(user, row.id, reasoning_effort="")
    )
    assert changed2 is True
    assert cleared.meta["reasoning_effort"] == ""

    with pytest.raises(HTTPException) as exc:
        asyncio.run(service.update_session_model(user, row.id, reasoning_effort="bogus"))
    assert exc.value.status_code == 422

    monkeypatch.setattr(
        build_models,
        "list_build_models",
        lambda db: _async_value({"bound": True, "models": [{"id": "fb"}]}),
    )
    with pytest.raises(HTTPException) as exc2:
        asyncio.run(service.update_session_model(user, row.id, model="unknown"))
    assert exc2.value.status_code == 422

    row.status = "running"
    with pytest.raises(HTTPException) as exc3:
        asyncio.run(service.update_session_model(user, row.id, reasoning_effort="low"))
    assert exc3.value.status_code == 409


def test_model_routes_registered():
    from main import app

    paths = app.openapi()["paths"]
    assert "get" in paths["/api/build/models"]
    assert "patch" in paths["/api/build/sessions/{session_id}/model"]


def _gateway_chain(primary_spec: BindingSpec):
    primary = _target(primary_spec, 1, "P1", "primary-model")
    fallback = _target(
        primary_spec,
        2,
        "P2",
        "fallback-model",
        is_primary=False,
        overrides={"context_window": 128000},
    )
    return build_models.BuildChain(
        selected=primary,
        chain=[primary, fallback],
        candidates=[primary, fallback],
        reasoning_effort="high",
    )


def _patch_gateway(monkeypatch, chain, servers):
    async def fake_headers(spec, grant):
        server = servers[int(spec.provider_id)]
        return f"http://127.0.0.1:{server.port}/v1", {"Authorization": "Bearer upstream"}

    async def fake_authorize(user_id, **_kw):
        return SimpleNamespace(id=user_id, role_id=3, is_active=True), None

    async def fake_chain(spec, grant):
        return chain

    monkeypatch.setattr(
        gateway,
        "grant_for",
        lambda token: GatewayGrant(
            token=token, user_id=7, tenant_id=1, session_id="s1"
        ),
    )
    monkeypatch.setattr(gateway, "_authorize_user", fake_authorize)
    monkeypatch.setattr(gateway, "gateway_gate_acquire", lambda user: None)
    monkeypatch.setattr(gateway, "gateway_gate_release", lambda user: None)
    monkeypatch.setattr(
        gateway, "_resolve_build_spec", lambda: (chain.selected.spec, None)
    )
    monkeypatch.setattr(gateway, "_resolve_build_chain", fake_chain)
    monkeypatch.setattr(gateway, "_upstream_headers", fake_headers)


def _spec(provider_id: int = 1) -> BindingSpec:
    return BindingSpec(
        role="build",
        model="primary-model",
        provider_id=provider_id,
        provider_name="P1",
        provider_kind="openai_compatible",
        base_url="https://a.example/v1",
    )


def _native_messages() -> list[dict]:
    return [
        {"role": "user", "content": "do it"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "bash", "arguments": "{}"},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "call_1", "content": "result"},
    ]


def test_gateway_retries_opencode_go_native_tool_history_as_flattened(monkeypatch):
    spec = BindingSpec(
        role="build",
        model="primary-model",
        provider_id=1,
        provider_name="P1",
        provider_kind="opencode_go",
        base_url=providers.OPENCODE_GO_BASE_URL,
    )
    primary = _target(spec, 1, "P1", "primary-model")
    chain = build_models.BuildChain(
        selected=primary, chain=[primary], candidates=[primary], reasoning_effort=None
    )
    seen: list[dict] = []

    def respond(payload):
        seen.append(payload)
        messages = payload.get("messages") or []
        if any(isinstance(m, dict) and m.get("role") == "tool" for m in messages):
            return (
                400,
                {
                    "error": {
                        "message": "Upstream request failed: [validation_error] Validation failed: input/7/output: must be string"
                    }
                },
                "application/json",
            )
        return (
            200,
            {
                "id": "chatcmpl-retry",
                "object": "chat.completion",
                "model": payload.get("model"),
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "ok"},
                        "finish_reason": "stop",
                    }
                ],
            },
            "application/json",
        )

    server = _UpstreamServer(respond)

    async def fake_usage(*args, **kwargs):
        return None

    _patch_gateway(monkeypatch, chain, {1: server})
    monkeypatch.setattr(gateway, "_usage_record", fake_usage)
    try:
        response = asyncio.run(
            gateway.chat_completions(
                _Request(
                    {
                        "model": "ametrine-build",
                        "messages": _native_messages(),
                        "tools": [{"type": "function"}],
                        "stream": False,
                    }
                )
            )
        )
    finally:
        server.close()
    assert response.status_code == 200
    assert len(seen) == 2
    assert seen[0]["messages"][1]["tool_calls"][0]["id"] == "call_1"
    assert all("tool_calls" not in row for row in seen[1]["messages"])
    assert any("[tool call bash]" in str(row.get("content")) for row in seen[1]["messages"])


def test_gateway_retries_transient_transport_errors(monkeypatch):
    chain = _gateway_chain(_spec())
    calls: list[int] = []

    class _FakeResponse:
        status_code = 200
        text = ""

        def json(self):
            return {
                "id": "chatcmpl-ok",
                "object": "chat.completion",
                "model": "primary-model",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "ok"},
                        "finish_reason": "stop",
                    }
                ],
            }

    class _FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, *args, **kwargs):
            calls.append(1)
            if len(calls) < 3:
                raise httpx.ConnectError("proxy down")
            return _FakeResponse()

    async def fake_usage(*args, **kwargs):
        return None

    dummy_server = _UpstreamServer(lambda p: (500, {}, "application/json"))
    _patch_gateway(monkeypatch, chain, {1: dummy_server})
    monkeypatch.setattr(gateway, "_client", lambda url: _FakeClient())
    monkeypatch.setattr(gateway, "_usage_record", fake_usage)
    monkeypatch.setenv("AMETRINE_BUILD_GATEWAY_TRANSPORT_RETRIES", "2")
    monkeypatch.setenv("AMETRINE_BUILD_GATEWAY_RETRY_DELAY", "0")
    try:
        response = asyncio.run(
            gateway.chat_completions(
                _Request(
                    {
                        "model": "ametrine-build",
                        "messages": [{"role": "user", "content": "hi"}],
                        "stream": False,
                    }
                )
            )
        )
    finally:
        dummy_server.close()
    assert response.status_code == 200
    assert len(calls) == 3


def test_gateway_session_model_and_effort_match_upstream(monkeypatch):
    chain = _gateway_chain(_spec())
    received = []

    def respond(payload):
        received.append(payload)
        return (
            200,
            {
                "id": "chatcmpl-1",
                "object": "chat.completion",
                "model": payload.get("model"),
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "ok"},
                        "finish_reason": "stop",
                    }
                ],
            },
            "application/json",
        )

    server = _UpstreamServer(respond)
    usage_calls = []

    async def fake_usage(spec_arg, raw_usage, t0, **kwargs):
        usage_calls.append({"model": spec_arg.model, **kwargs})

    _patch_gateway(monkeypatch, chain, {1: server, 2: server})
    monkeypatch.setattr(gateway, "_usage_record", fake_usage)
    messages = _native_messages()
    body = {
        "model": "ametrine-build",
        "messages": messages,
        "tools": [{"type": "function", "function": {"name": "bash"}}],
        "stream": False,
        "reasoning_effort": "low",
    }
    try:
        response = asyncio.run(gateway.chat_completions(_Request(body)))
    finally:
        server.close()
    assert response.status_code == 200
    assert received[0]["model"] == "primary-model"
    assert received[0]["reasoning_effort"] == "high"
    assert received[0]["messages"] == messages
    assert usage_calls and usage_calls[-1]["status"] == "ok"


@pytest.mark.parametrize("first_status", [429, 503])
def test_gateway_falls_back_to_second_provider(monkeypatch, first_status):
    chain = _gateway_chain(_spec())

    def respond_primary(payload):
        return first_status, {"error": {"message": "busy"}}, "application/json"

    def respond_fallback(payload):
        return (
            200,
            {
                "id": "chatcmpl-fb",
                "object": "chat.completion",
                "model": payload.get("model"),
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "from fallback"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 3, "completion_tokens": 2},
            },
            "application/json",
        )

    primary = _UpstreamServer(respond_primary)
    fallback = _UpstreamServer(respond_fallback)
    usage_calls = []

    async def fake_usage(spec_arg, raw_usage, t0, **kwargs):
        usage_calls.append({"model": spec_arg.model, **kwargs})

    _patch_gateway(monkeypatch, chain, {1: primary, 2: fallback})
    monkeypatch.setattr(gateway, "_usage_record", fake_usage)
    messages = _native_messages()
    body = {"model": "ametrine-build", "messages": messages, "stream": False}
    try:
        response = asyncio.run(gateway.chat_completions(_Request(body)))
    finally:
        primary.close()
        fallback.close()
    assert response.status_code == 200
    assert json.loads(response.body)["model"] == "fallback-model"
    assert len(primary.requests) == 1
    assert len(fallback.requests) == 1
    assert fallback.requests[0]["model"] == "fallback-model"
    assert fallback.requests[0]["reasoning_effort"] == "high"
    assert fallback.requests[0]["messages"] == messages
    assert response.headers.get("X-Ametrine-Fallback-Attempt") == "2"
    assert response.headers.get("X-Ametrine-Build-Model") == "fallback-model"
    assert [call["status"] for call in usage_calls] == ["error", "ok"]
    assert usage_calls[0]["http_status"] == first_status


def test_gateway_reports_clear_error_when_all_fallbacks_fail(monkeypatch):
    chain = _gateway_chain(_spec())

    def respond(payload):
        return 503, {"error": {"message": "down"}}, "application/json"

    primary = _UpstreamServer(respond)
    fallback = _UpstreamServer(respond)

    async def fake_usage(*args, **kwargs):
        return None

    _patch_gateway(monkeypatch, chain, {1: primary, 2: fallback})
    monkeypatch.setattr(gateway, "_usage_record", fake_usage)
    try:
        response = asyncio.run(
            gateway.chat_completions(
                _Request(
                    {
                        "model": "ametrine-build",
                        "messages": [{"role": "user", "content": "hi"}],
                        "stream": False,
                    }
                )
            )
        )
    finally:
        primary.close()
        fallback.close()
    assert response.status_code == 502
    message = json.loads(response.body)["error"]["message"]
    assert "所有 Build 模型候选均失败" in message
    assert "P1/primary-model" in message
    assert "P2/fallback-model" in message
    assert len(primary.requests) == 1 and len(fallback.requests) == 1


def test_gateway_does_not_fallback_on_non_retryable_400(monkeypatch):
    chain = _gateway_chain(_spec())

    def respond(payload):
        return 400, {"error": {"message": "bad request"}}, "application/json"

    primary = _UpstreamServer(respond)
    fallback = _UpstreamServer(respond)

    async def fake_usage(*args, **kwargs):
        return None

    _patch_gateway(monkeypatch, chain, {1: primary, 2: fallback})
    monkeypatch.setattr(gateway, "_usage_record", fake_usage)
    try:
        response = asyncio.run(
            gateway.chat_completions(
                _Request(
                    {
                        "model": "ametrine-build",
                        "messages": [{"role": "user", "content": "hi"}],
                        "stream": False,
                    }
                )
            )
        )
    finally:
        primary.close()
        fallback.close()
    assert response.status_code == 400
    assert len(primary.requests) == 1
    assert fallback.requests == []


def test_gateway_streaming_fallback_preserves_native_history(monkeypatch):
    chain = _gateway_chain(_spec())

    def respond_primary(payload):
        return 429, {"error": {"message": "rate limited"}}, "application/json"

    def respond_fallback(payload):
        chunks = (
            'data: {"choices":[{"delta":{"content":"ok"}}]}\n\n'
            'data: {"usage":{"prompt_tokens":2,"completion_tokens":1}}\n\n'
            "data: [DONE]\n\n"
        )
        return 200, chunks, "text/event-stream"

    primary = _UpstreamServer(respond_primary)
    fallback = _UpstreamServer(respond_fallback)
    usage_calls = []

    async def fake_usage(spec_arg, raw_usage, t0, **kwargs):
        usage_calls.append({"model": spec_arg.model, **kwargs})

    _patch_gateway(monkeypatch, chain, {1: primary, 2: fallback})
    monkeypatch.setattr(gateway, "_usage_record", fake_usage)
    messages = _native_messages()
    body = {"model": "ametrine-build", "messages": messages, "stream": True}

    async def collect(response: StreamingResponse) -> bytes:
        chunks = []
        async for chunk in response.body_iterator:
            chunks.append(chunk)
        return b"".join(chunks)

    async def run():
        response = await gateway.chat_completions(_Request(body))
        assert response.status_code == 200
        assert response.headers.get("content-type", "").startswith("text/event-stream")
        return await collect(response)

    try:
        payload = asyncio.run(run())
    finally:
        primary.close()
        fallback.close()
    assert b"ok" in payload
    assert len(primary.requests) == 1
    assert len(fallback.requests) == 1
    assert fallback.requests[0]["model"] == "fallback-model"
    assert fallback.requests[0]["reasoning_effort"] == "high"
    assert fallback.requests[0]["messages"] == messages
    assert usage_calls[0]["status"] == "error"
    assert usage_calls[-1]["status"] == "ok"


def test_provider_sync_saves_discovered_model_metadata(monkeypatch):
    row = SimpleNamespace(
        id=5,
        name="Remote",
        kind="openai_compatible",
        base_url="https://api.example/v1",
        enabled=True,
        extra={
            "models": ["old"],
            "model_info": {"old": {"context_window": 1}},
        },
        credential_hint="",
        credential_ciphertext=None,
        credential_key_version=1,
        tenant_id=1,
    )

    class _Db:
        async def commit(self):
            return None

        async def refresh(self, obj):
            return None

    async def fake_provider_row(db, pid):
        return row

    def fake_discover(provider_row):
        return {
            "ok": True,
            "latency_ms": 10,
            "models": ["m1"],
            "model_info": {"m1": {"context_window": 200000}},
            "detail": "1 个模型",
        }

    monkeypatch.setattr(
        inference_controller.providers, "get_provider_row", fake_provider_row
    )
    monkeypatch.setattr(inference_controller.providers, "test_connection", fake_discover)

    async def fake_refresh(db):
        return {}

    monkeypatch.setattr(inference_controller.bindings, "refresh", fake_refresh)
    monkeypatch.setattr(inference_controller.bindings, "notify_changed", lambda: None)
    result = asyncio.run(inference_controller.sync_provider_models(5, db=_Db()))
    assert result["provider"]["extra"]["models"] == ["m1"]
    assert row.extra["model_info"]["m1"]["context_window"] == 200000
    assert "old" not in row.extra["model_info"]
