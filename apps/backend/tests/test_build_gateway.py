from __future__ import annotations

from pathlib import Path

from src.build import lock
from src.build.dsh import sanitized_env
from src.build.gateway import (_flatten_tool_history, _normalize_messages,
                               _upstream_payload)
from src.build.service import _scan_workspace
from src.inference.bindings import BindingSpec


def test_lock_matches_runtime_contract():
    data = lock.load_lock()
    assert data["version"] == "0.3.0-rc.2"
    assert data["sdk"]["server_info_name"] == "deepseek-harness-sdk-runtime"
    assert lock.bundle_name() == "@ametrine/dsh-bundle"
    assert lock.gateway_base().endswith("/api/build/gateway/v1")


def test_normalize_messages_flattens_text_and_fills_empty_tool_content():
    messages = [
        {"role": "user", "content": [{"text": "hello"}, {"text": "world"}]},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "bash", "arguments": "{}"}}],
        },
        {"role": "tool", "tool_call_id": "c1", "content": [{"type": "text", "text": "ok"}]},
    ]
    out = _normalize_messages(messages)
    assert out[0]["content"] == "hello\nworld"
    assert out[1]["content"] == ""
    assert out[2]["content"] == "ok"


def test_flatten_tool_history_removes_native_tool_roundtrip():
    messages = [
        {"role": "user", "content": "do it"},
        {
            "role": "assistant",
            "content": "",
            "reasoning_details": [{"type": "reasoning.text", "text": "why"}],
            "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "bash", "arguments": "{\"command\":\"ls\"}"}}],
        },
        {"role": "tool", "tool_call_id": "c1", "content": "a.txt"},
        {"role": "user", "content": "continue"},
    ]
    out = _flatten_tool_history(messages)
    assert all("tool_calls" not in row for row in out)
    assert all("reasoning_details" not in row for row in out)
    assert out[1]["role"] == "assistant"
    assert "[tool call bash]" in out[1]["content"]
    assert out[2] == {"role": "user", "content": "[tool result bash]\na.txt"}


def test_upstream_payload_uses_bound_model_and_flattens_opencode_go():
    spec = BindingSpec(
        role="llm",
        model="bound-model",
        provider_kind="opencode_go",
        base_url="https://opencode.ai/inference/go/openai/v1",
    )
    body = {
        "model": "ametrine-build",
        "messages": [
            {"role": "user", "content": "hi"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "bash", "arguments": "{}"}}],
            },
            {"role": "tool", "tool_call_id": "c1", "content": "ok"},
            {"role": "user", "content": "go on"},
        ],
        "tools": [{"type": "function"}],
        "stream": True,
    }
    payload = _upstream_payload(body, spec)
    assert payload["model"] == "bound-model"
    assert payload["tools"] == [{"type": "function"}]
    assert all("tool_calls" not in row for row in payload["messages"])
    assert payload["stream_options"] == {"include_usage": True}


def test_scan_workspace_records_relative_files(tmp_path: Path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.py").write_text("print('hi')\n", encoding="utf-8")
    (tmp_path / "README.md").write_text("# hi\n", encoding="utf-8")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "x.js").write_text("ignored", encoding="utf-8")
    found = {item["path"]: item for item in _scan_workspace(tmp_path)}
    assert set(found) == {"src/main.py", "README.md"}
    assert found["src/main.py"]["kind"] == "code"
    assert found["README.md"]["kind"] == "markdown"
    assert len(found["README.md"]["sha256"]) == 64


def test_sanitized_env_strips_provider_and_db_secrets(monkeypatch):
    monkeypatch.setenv("PROVIDER_KEY_ENCRYPTION_KEY", "secret")
    monkeypatch.setenv("POSTGRE_ADDR", "postgresql://x")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-x")
    monkeypatch.setenv("PATH", "/usr/bin")
    env = sanitized_env()
    assert "PROVIDER_KEY_ENCRYPTION_KEY" not in env
    assert "POSTGRE_ADDR" not in env
    assert "OPENAI_API_KEY" not in env
    assert env["PATH"] == "/usr/bin"
