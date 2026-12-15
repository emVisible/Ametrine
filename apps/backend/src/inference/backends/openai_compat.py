"""OpenAI 兼容服务适配器（chat / embeddings / rerank）。

一个适配器覆盖 OpenAI、DeepSeek、阿里百炼兼容端点、智谱、Moonshot、MiniMax、
SiliconFlow、OpenRouter、vLLM、Ollama、LiteLLM 等所有说 `/v1/chat/completions` 的服务。
重排没有统一标准：默认按 `{model, query, documents, top_n}` 发到 `{base}/rerank`
（SiliconFlow / Jina / Cohere 的常见形状），`extra.rerank_style="dashscope"` 走原生的
`services/rerank/text-rerank/text-rerank` 请求体。

关键口径：
* 流式请求总是带 `stream_options: {"include_usage": true}`；若上游明确因它 400，去掉重试一次。
* 只重试一次（429/5xx/超时），且只在还没向调用方 yield 任何 chunk 之前——流开始之后
  重试会拼接出两个回答。`Retry-After` 优先，封顶 2 秒（交互回复不能让用户干等）。
* 错误消息永不包含 API key；上游响应体只截 160 字。
* 每次调用在适配层单点记 usage（`src.inference.usage.record`），调用点不用记得。
"""

from __future__ import annotations

import json
import time
from typing import Any, Iterator, Optional
from uuid import uuid4

import httpx

from .. import crypto, providers, usage
from ..bindings import BindingSpec
from . import base

_RETRYABLE = {408, 429, 500, 502, 503, 504, 529}
_CTX_HINTS = (
    "context length",
    "context_length",
    "maximum context",
    "too many tokens",
    "context window",
    "maximum number of tokens",
    "input is too long",
    "prompt is too long",
)
_BODY_MAX = 160


def _retry_after_seconds(headers: Any) -> float:
    try:
        raw = headers.get("retry-after") or headers.get("Retry-After")
        if not raw:
            return 0.0
        return max(0.0, float(str(raw).strip()))
    except Exception:  # noqa: BLE001
        return 0.0


class OpenAICompatBackend:
    def __init__(self, spec: BindingSpec):
        self.spec = spec
        self.extra = dict(spec.extra or {})
        self.params = dict(spec.params or {})

    # ── 连接信息 ────────────────────────────────────────────────────────

    def _base_url(self) -> str:
        base = providers.default_base_url_for(self.spec.provider_kind, self.spec.base_url or "")
        base = (base or "").strip().rstrip("/")
        if not base:
            raise base_provider_unavailable(
                f"Provider「{self.spec.provider_name}」没有配置 base_url"
            )
        return base

    def _api_key(self) -> Optional[str]:
        if self.spec.credential_ciphertext is None:
            return None
        if self.spec.provider_id is None:
            return None
        try:
            return crypto.decrypt(
                self.spec.credential_ciphertext,
                self.spec.credential_nonce,
                aad=crypto.aad_for(self.spec.provider_id),
            )
        except crypto.CryptoUnavailable as exc:
            raise base.ProviderUnavailable(str(exc)) from exc

    def _is_opencode_go(self) -> bool:
        return providers.is_opencode_go_target(
            self.spec.provider_kind, self.spec.base_url or ""
        )

    def _session_id(self, generate_config: Optional[dict] = None) -> str:
        """OpenCode Go 的会话标识：同一对话稳定，换对话变化，便于路由与 prompt 缓存。"""
        cfg = generate_config or {}
        raw = cfg.get("session_id") or cfg.get("conversation_id") or self.extra.get("session_id")
        text = str(raw).strip() if raw is not None else ""
        if not text:
            text = f"ametrine-{uuid4()}"
        return text[:128]

    def _headers(
        self, *, session_id: Optional[str] = None, chat: bool = False
    ) -> dict:
        headers = {
            "Accept": "application/json",
            "User-Agent": providers.app_user_agent(),
        }
        key = self._api_key()
        if key:
            headers["Authorization"] = f"Bearer {key}"
        for k, v in dict(self.extra.get("headers") or {}).items():
            if isinstance(k, str) and isinstance(v, str) and k.lower() != "authorization":
                headers[k] = v
        if chat and self._is_opencode_go():
            # 文档要求每个对话带稳定的 x-opencode-session；没有对话上下文的探测调用
            # 也会在 _session_id 里生成一个非空 ID，避免上游回 MissingSessionID 400。
            headers[providers.OPENCODE_GO_SESSION_HEADER] = session_id or self._session_id()
        return headers

    def _client(self, url: str, read_timeout: float = 120.0) -> httpx.Client:
        return providers.make_http_client(url, read_timeout=read_timeout)

    def _record(self, role: str, raw_usage: Any, t0: float, status: str = "ok", error_class: Optional[str] = None) -> None:
        usage.record(
            role=role,
            model=self.spec.model,
            provider_kind=self.spec.provider_kind,
            provider_id=self.spec.provider_id,
            raw_usage=raw_usage,
            latency_ms=int((time.monotonic() - t0) * 1000),
            status=status,
            error_class=error_class,
        )

    # ── 错误映射 ────────────────────────────────────────────────────────

    def _raise_status(self, status: int, body: str, headers: Any) -> None:
        text = (body or "").strip()
        low = text.lower()
        snippet = text[:_BODY_MAX]
        if status in (401, 403):
            if status == 403 and ("entitlement" in low or "subscription" in low):
                raise base.ProviderAuthError(
                    f"Provider「{self.spec.provider_name}」拒绝访问（HTTP 403）"
                    + (f"：{snippet}" if snippet else "")
                    + "。请确认工作区已开通 OpenCode Go 订阅，且使用的是该工作区的个人密钥或服务账号密钥。"
                )
            raise base.ProviderAuthError(
                f"Provider「{self.spec.provider_name}」拒绝了密钥（HTTP {status}）。"
                "到管理台「模型推理」页更新该 Provider 的 API Key。"
                + (f"：{snippet}" if snippet else "")
            )
        if status == 429:
            retry_after = _retry_after_seconds(headers)
            wait = base.retry_hint(retry_after)
            raise base.ProviderRateLimited(
                f"Provider「{self.spec.provider_name}」限流或额度不足（HTTP 429）"
                + (f"；{wait}" if wait else "")
                + (f"：{snippet}" if snippet else ""),
                retry_after=retry_after,
            )
        if status == 404:
            raise base.ProviderModelMissing(
                f"Provider「{self.spec.provider_name}」没有模型「{self.spec.model}」（HTTP 404）。"
                "到管理台检查绑定的模型名，或点「发现模型」看它提供哪些。"
            )
        if status in (400, 422):
            if any(h in low for h in _CTX_HINTS):
                raise base.ProviderContextTooLong(
                    f"上下文超过模型「{self.spec.model}」允许的长度（HTTP {status}）：{snippet}"
                )
            raise base.ProviderBadRequest(
                f"Provider「{self.spec.provider_name}」拒绝了请求（HTTP {status}）"
                + (f"：{snippet}" if snippet else "")
            )
        if status in _RETRYABLE or status >= 500:
            retry_after = _retry_after_seconds(headers)
            wait = base.retry_hint(retry_after)
            raise base.ProviderUnavailable(
                f"Provider「{self.spec.provider_name}」服务端错误（HTTP {status}）"
                + (f"；{wait}" if wait else "")
                + (f"：{snippet}" if snippet else ""),
                retry_after=retry_after,
            )
        raise base.ProviderBadRequest(
            f"Provider「{self.spec.provider_name}」返回意外状态 HTTP {status}"
            + (f"：{snippet}" if snippet else "")
        )

    def _transport_error(self, exc: Exception) -> base.ProviderError:
        if isinstance(exc, httpx.TimeoutException):
            return base.ProviderUnavailable(
                f"Provider「{self.spec.provider_name}」响应超时。检查网络/代理，或稍后重试。"
            )
        return base.ProviderUnavailable(
            f"连不上 Provider「{self.spec.provider_name}」（{type(exc).__name__}: {str(exc)[:120]}）"
        )

    # ── Chat ────────────────────────────────────────────────────────────

    def _chat_payload(self, messages: list, generate_config: dict, *, stream: bool, include_stream_options: bool = True) -> dict:
        payload: dict = {"model": self.spec.model, "messages": messages}
        max_tokens = generate_config.get("max_tokens") or self.params.get("max_tokens") or self.extra.get("max_tokens")
        if max_tokens:
            payload["max_tokens"] = int(max_tokens)
        for opt in ("temperature", "top_p", "presence_penalty", "frequency_penalty", "seed"):
            if opt in self.params:
                payload[opt] = self.params[opt]
        extra_payload = self.extra.get("payload")
        if isinstance(extra_payload, dict):
            payload.update(extra_payload)
        if stream:
            payload["stream"] = True
            if include_stream_options:
                payload["stream_options"] = {"include_usage": True}
        else:
            payload["stream"] = False
        return payload

    def chat(self, *, messages: list, generate_config: Optional[dict] = None) -> Iterator[dict]:
        generate_config = dict(generate_config or {})
        stream = bool(generate_config.get("stream", True))
        url = self._base_url() + "/chat/completions"
        t0 = time.monotonic()
        include_stream_options = True
        retried = False
        recorded = False
        go_session = self._session_id(generate_config) if self._is_opencode_go() else None

        def record(raw_usage, status: str = "ok", error_class: Optional[str] = None) -> None:
            nonlocal recorded
            if recorded:
                return
            recorded = True
            self._record("llm", raw_usage, t0, status=status, error_class=error_class)

        try:
            while True:
                payload = self._chat_payload(
                    messages, generate_config, stream=stream, include_stream_options=include_stream_options
                )
                started = False
                try:
                    if not stream:
                        with self._client(url, read_timeout=float(generate_config.get("timeout", 180.0))) as client:
                            resp = client.post(
                                url, json=payload,
                                headers=self._headers(session_id=go_session, chat=True),
                            )
                        if resp.status_code >= 400:
                            if (
                                not retried
                                and resp.status_code in (400, 422)
                                and "stream_options" in resp.text.lower()
                            ):
                                include_stream_options = False
                                retried = True
                                continue
                            self._raise_status(resp.status_code, resp.text, resp.headers)
                        body = resp.json()
                        raw_usage = body.get("usage") if isinstance(body, dict) else None
                        choices = body.get("choices") if isinstance(body, dict) else None
                        first = choices[0] if choices else {}
                        message = first.get("message") or {}
                        chunk = {
                            "id": body.get("id") if isinstance(body, dict) else None,
                            "model": body.get("model") if isinstance(body, dict) else self.spec.model,
                            "choices": [
                                {
                                    "index": 0,
                                    "delta": {"content": message.get("content") or ""},
                                    "finish_reason": first.get("finish_reason") or "stop",
                                }
                            ],
                        }
                        if raw_usage:
                            chunk["usage"] = raw_usage
                        record(raw_usage)
                        yield chunk
                        return

                    with self._client(url, read_timeout=float(generate_config.get("timeout", 120.0))) as client:
                        with client.stream(
                            "POST", url, json=payload,
                            headers=self._headers(session_id=go_session, chat=True),
                        ) as resp:
                            if resp.status_code >= 400:
                                body = resp.read().decode("utf-8", "replace")
                                if (
                                    not retried
                                    and resp.status_code in (400, 422)
                                    and "stream_options" in body.lower()
                                ):
                                    include_stream_options = False
                                    retried = True
                                    # 不能带着已打开的响应继续重试：退出 with 后循环下一次
                                    raise _RetryLoop()
                                self._raise_status(resp.status_code, body, resp.headers)
                            raw_usage = None
                            pending_final = None
                            for line in resp.iter_lines():
                                if not line:
                                    continue
                                text = line.strip()
                                if not text.startswith("data:"):
                                    continue
                                data = text[5:].strip()
                                if data == "[DONE]":
                                    break
                                try:
                                    chunk = json.loads(data)
                                except json.JSONDecodeError:
                                    continue
                                if not isinstance(chunk, dict):
                                    continue
                                if chunk.get("error"):
                                    err = chunk["error"]
                                    msg = err.get("message") if isinstance(err, dict) else str(err)
                                    raise base.ProviderUnavailable(
                                        f"Provider「{self.spec.provider_name}」在流中报错：{str(msg)[:160]}"
                                    )
                                if chunk.get("usage"):
                                    raw_usage = chunk["usage"]
                                choices = chunk.get("choices") or []
                                finish = bool(choices) and bool(choices[0].get("finish_reason"))
                                if pending_final is not None:
                                    # 已经在等收尾：后续 chunk 只用来把 usage 并进 final
                                    continue
                                if finish and not chunk.get("usage"):
                                    # OpenAI 把 usage 放在 finish 之后的独立 chunk 里。
                                    # 消费者看到 finish_reason 就会 break，所以这里先扣住 final，
                                    # 把 usage 并到同一块再发，确保「停了也能记账」。
                                    pending_final = chunk
                                    continue
                                if chunk.get("usage"):
                                    record(raw_usage)
                                started = True
                                yield chunk
                            if pending_final is not None:
                                if raw_usage and not pending_final.get("usage"):
                                    pending_final["usage"] = raw_usage
                                record(pending_final.get("usage") or raw_usage)
                                started = True
                                yield pending_final
                            if not recorded:
                                record(raw_usage)
                            return
                except _RetryLoop:
                    continue
                except base.ProviderError as exc:
                    if (
                        not started
                        and not retried
                        and float(getattr(exc, "retry_after", 0.0) or 0.0) <= 10
                        and (
                            isinstance(exc, base.ProviderUnavailable)
                            or isinstance(exc, base.ProviderRateLimited)
                        )
                    ):
                        retried = True
                        delay = min(2.0, exc.retry_after or 0.5)
                        time.sleep(delay)
                        continue
                    record(None, status="error", error_class=type(exc).__name__)
                    raise
                except Exception as exc:  # noqa: BLE001 网络/传输类
                    mapped = self._transport_error(exc)
                    if not started and not retried:
                        retried = True
                        time.sleep(0.5)
                        continue
                    record(None, status="error", error_class=type(mapped).__name__)
                    raise mapped from exc
        finally:
            if stream and not recorded:
                # 消费方提前关闭（断开/break）：不写 0，标 cancelled 表明这次可能已被上游计费
                record(None, status="cancelled")

    # ── Embeddings ──────────────────────────────────────────────────────

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        url = self._base_url() + "/embeddings"
        batch_size = max(1, int(self.extra.get("max_batch") or 32))
        out: list[list[float]] = []
        for start in range(0, len(texts), batch_size):
            batch = texts[start : start + batch_size]
            payload: dict = {"model": self.spec.model, "input": batch}
            if self.params.get("dimensions"):
                payload["dimensions"] = int(self.params["dimensions"])
            if self.extra.get("encoding_format"):
                payload["encoding_format"] = self.extra["encoding_format"]
            body = self._post_json(url, payload, role="embedding")
            data = body.get("data") if isinstance(body, dict) else None
            if not isinstance(data, list):
                raise base.ProviderBadRequest(
                    f"Provider「{self.spec.provider_name}」的 embeddings 响应缺少 data"
                )
            ordered = sorted(
                data,
                key=lambda item: item.get("index", 0) if isinstance(item, dict) else 0,
            )
            for item in ordered:
                vec = item.get("embedding") if isinstance(item, dict) else None
                if not isinstance(vec, list):
                    raise base.ProviderBadRequest("embeddings 响应里的 embedding 不是数组")
                out.append([float(x) for x in vec])
        return out

    def embed_query(self, text: str) -> list[float]:
        return self.embed_documents([text])[0]

    # ── Rerank ──────────────────────────────────────────────────────────

    def rerank(self, texts: list[str], query: str, top_n: int, *args: Any, **kwargs: Any) -> dict:
        if not texts:
            return {"results": []}
        style = str(self.params.get("rerank_style") or self.extra.get("rerank_style") or "openai").lower()
        base_url = self._base_url()
        if style == "dashscope":
            url = base_url + "/services/rerank/text-rerank/text-rerank"
            payload = {
                "model": self.spec.model,
                "input": {"query": query, "documents": list(texts)},
                "parameters": {"top_n": int(top_n), "return_documents": True},
            }
        else:
            url = base_url + "/rerank"
            payload = {
                "model": self.spec.model,
                "query": query,
                "documents": list(texts),
                "top_n": int(top_n),
            }
        body = self._post_json(url, payload, role="rerank")
        raw_results = []
        if isinstance(body, dict):
            raw_results = body.get("results") or (body.get("output") or {}).get("results") or []
        normalized = []
        for item in raw_results:
            if not isinstance(item, dict):
                continue
            idx = item.get("index")
            if not isinstance(idx, int) or not (0 <= idx < len(texts)):
                continue
            score = item.get("relevance_score")
            if score is None:
                score = item.get("score")
            try:
                score = float(score) if score is not None else 0.0
            except (TypeError, ValueError):
                score = 0.0
            normalized.append(
                {
                    "index": idx,
                    "relevance_score": score,
                    "document": {"text": texts[idx]},
                }
            )
        normalized.sort(key=lambda r: r["relevance_score"], reverse=True)
        return {"results": normalized[: int(top_n)] if top_n else normalized}

    # ── 公共 JSON 调用（embeddings / rerank 共用）───────────────────────

    def _post_json(self, url: str, payload: dict, *, role: str) -> Any:
        t0 = time.monotonic()
        retried = False
        while True:
            try:
                with self._client(url, read_timeout=float(self.params.get("timeout", 60.0))) as client:
                    resp = client.post(url, json=payload, headers=self._headers())
                if resp.status_code >= 400:
                    self._raise_status(resp.status_code, resp.text, resp.headers)
                body = resp.json()
                raw_usage = body.get("usage") if isinstance(body, dict) else None
                self._record(role, raw_usage, t0)
                return body
            except base.ProviderError as exc:
                if (
                    not retried
                    and float(getattr(exc, "retry_after", 0.0) or 0.0) <= 10
                    and (
                        isinstance(exc, base.ProviderUnavailable)
                        or isinstance(exc, base.ProviderRateLimited)
                    )
                ):
                    retried = True
                    time.sleep(min(2.0, exc.retry_after or 0.5))
                    continue
                self._record(role, None, t0, status="error", error_class=type(exc).__name__)
                raise
            except Exception as exc:  # noqa: BLE001
                mapped = self._transport_error(exc)
                if not retried:
                    retried = True
                    time.sleep(0.5)
                    continue
                self._record(role, None, t0, status="error", error_class=type(mapped).__name__)
                raise mapped from exc

    # ── 发现 ────────────────────────────────────────────────────────────

    def models(self) -> list[str]:
        if self._is_opencode_go():
            result = providers.probe_opencode_go_models(self._api_key(), self.extra)
        else:
            result = providers.probe_models(self._base_url(), self._api_key(), self.extra)
        if not result.get("ok"):
            raise base.ProviderUnavailable(
                f"Provider「{self.spec.provider_name}」模型列表读取失败：{result.get('detail', '')}"
            )
        return list(result.get("models") or [])


class _RetryLoop(Exception):
    """内部控制流：需要去掉 stream_options 重试一次。"""


def base_provider_unavailable(message: str) -> base.ProviderUnavailable:
    return base.ProviderUnavailable(message)
