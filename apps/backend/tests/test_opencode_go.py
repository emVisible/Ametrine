from __future__ import annotations

from src.inference import providers
from src.inference.backends.base import ProviderRateLimited, retry_hint
from src.inference.backends.openai_compat import OpenAICompatBackend
from src.inference.bindings import BindingSpec
from src.llm.streaming import public_stream_error


def _spec(kind: str, base_url: str = "") -> BindingSpec:
    return BindingSpec(
        role="llm",
        model="glm-5.3",
        provider_id=7,
        provider_name="OpenCode Go",
        provider_kind=kind,
        base_url=base_url,
    )


def test_opencode_go_base_url_is_fixed():
    assert (
        providers.default_base_url_for(providers.OPENCODE_GO, "")
        == providers.OPENCODE_GO_BASE_URL
        == "https://opencode.ai/inference/go/openai/v1"
    )
    # 通用 provider 填成 Go 地址时也按 Go 规范处理（兼容老配置）
    assert providers.is_opencode_go_target(
        "openai_compatible", "https://opencode.ai/inference/go/openai/v1"
    )
    assert providers.is_opencode_go_target(
        "openai_compatible", "https://opencode.ai/inference/go/openai/v1"
    )
    assert not providers.is_opencode_go_target(
        "openai_compatible", "https://opencode.ai/inference/openai/v1"
    )


def test_opencode_go_models_filter_out_decision_models():
    body = {
        "data": [
            {"id": "glm-5.3", "type": "chat"},
            {"id": "qwen3-embedding-8b", "type": "embedding"},
            {"id": "jev-1.14", "type": "decision"},
            {"id": "glm-5.3", "type": "chat"},
        ]
    }
    assert providers._parse_opencode_go_models(body) == ["glm-5.3", "qwen3-embedding-8b"]


def test_opencode_go_chat_headers_include_session_and_user_agent():
    backend = OpenAICompatBackend(_spec(providers.OPENCODE_GO))
    headers = backend._headers(session_id="conv-123", chat=True)
    assert headers["x-opencode-session"] == "conv-123"
    assert headers["User-Agent"].startswith("Ametrine/")
    # embeddings/rerank 不需要会话头
    assert "x-opencode-session" not in backend._headers(chat=False)
    # 没有对话上下文时也要有一个非空会话 ID，避免上游 400 MissingSessionID
    fallback = backend._session_id({})
    assert fallback.startswith("ametrine-")
    assert backend._session_id({"session_id": "conv-abc"}) == "conv-abc"


def test_generic_provider_pointing_at_go_endpoint_gets_session_header():
    backend = OpenAICompatBackend(
        _spec("openai_compatible", "https://opencode.ai/inference/go/openai/v1")
    )
    headers = backend._headers(session_id="conv-9", chat=True)
    assert headers["x-opencode-session"] == "conv-9"
    assert headers["User-Agent"].startswith("Ametrine/")


def test_plain_openai_provider_does_not_send_go_session_header():
    backend = OpenAICompatBackend(
        _spec("openai_compatible", "https://api.example.com/v1")
    )
    headers = backend._headers(session_id="conv-9", chat=True)
    assert "x-opencode-session" not in headers
    assert headers["User-Agent"].startswith("Ametrine/")


def test_provider_errors_are_public_in_stream_and_carry_retry_hint():
    exc = ProviderRateLimited("Provider「OpenCode Go」限流或额度不足（HTTP 429）", retry_after=3754)
    assert isinstance(exc, Exception)
    assert public_stream_error(exc).startswith("Provider「OpenCode Go」")
    assert public_stream_error(RuntimeError("secret path /x")) is None
    assert "小时" in retry_hint(3754)
    assert "分钟" in retry_hint(180)
    assert "秒" in retry_hint(12)
