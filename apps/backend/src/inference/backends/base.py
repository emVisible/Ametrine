"""远程/本地推理后端的统一错误类型与契约。

内部聊天流保持现有调用点的形状不变：OpenAI 兼容 chunk（`choices[0].delta...`）。
`stream_by_token` / `_chunk_content` 早就按这个形状写，适配器把各家翻译成它即可。
"""

from __future__ import annotations

from typing import Any, Iterator, Protocol


def retry_hint(seconds: float) -> str:
    """把人话版的等待提示交给界面，而不是让用户猜 Retry-After 的秒数。"""
    try:
        total = int(round(float(seconds or 0)))
    except (TypeError, ValueError):
        return ""
    if total <= 0:
        return ""
    if total < 60:
        return f"约 {total} 秒后可重试"
    minutes = round(total / 60)
    if minutes < 60:
        return f"约 {max(1, minutes)} 分钟后可重试"
    hours, mins = divmod(minutes, 60)
    tail = f" {mins} 分钟" if mins else ""
    return f"约 {hours} 小时{tail}后可重试"


class ProviderError(Exception):
    """远程 Provider 调用失败的共同基类；`http_status` 是对外的状态码。"""

    http_status = 502

    def __init__(self, message: str, retry_after: float = 0.0):
        super().__init__(message)
        self.retry_after = max(0.0, float(retry_after or 0.0))


class ProviderUnavailable(ProviderError):
    """连不上 / 超时 / 5xx / 被停用 / 凭据解不开 → 503。"""

    http_status = 503


class ProviderRateLimited(ProviderError):
    """上游限流或额度耗尽 → 429（带上游 Retry-After）。"""

    http_status = 429


class ProviderAuthError(ProviderError):
    """上游拒绝密钥 → 503（不是调用方的错；提示去管理台更新 key）。"""

    http_status = 503


class ProviderBadRequest(ProviderError):
    """请求本身被上游拒绝（400/422）→ 400。"""

    http_status = 400


class ProviderContextTooLong(ProviderBadRequest):
    """上下文超长 → 400，并给出可行动的话。"""


class ProviderModelMissing(ProviderError):
    """上游不认识这个模型（404）→ 503 并提示改绑定。"""

    http_status = 503


class ChatBackend(Protocol):
    def chat(self, *, messages: list, generate_config: dict) -> Iterator[dict]: ...


class EmbeddingBackend(Protocol):
    def embed_documents(self, texts: list[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


class RerankBackend(Protocol):
    def rerank(self, texts: list[str], query: str, top_n: int, *args: Any, **kwargs: Any) -> dict: ...
