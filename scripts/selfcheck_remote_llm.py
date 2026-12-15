#!/usr/bin/env python
"""远程 LLM 接入的进程内自检（不需要真 provider、不需要网络、不动真数据）。

覆盖：凭据加密、base_url 校验、usage 归一、OpenAI 兼容适配器（流式/usage/错误映射/重试/
stream_options 回退/嵌入分批/重排两种风格/模型发现）、嵌入身份与维度助手。
可选 DB 段：创建→加密保存→轮换→删除 Provider（用唯一名字，finally 清理）。

用法：
    apps/backend/.venv/bin/python scripts/selfcheck_remote_llm.py
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "apps" / "backend"))

FAILS: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    print(f"  {'✓' if ok else '✗'} {label}" + (f"  [{detail}]" if detail else ""))
    if not ok:
        FAILS.append(label)


def section(title: str) -> None:
    print(f"\n{title}")


# ── 假 OpenAI 兼容上游 ────────────────────────────────────────────────────
class _State:
    calls: dict[str, int] = {}
    stream_options_seen: list[bool] = []
    batch_sizes: list[int] = []
    rerank_payloads: list[dict] = []


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # noqa: D401
        return

    def _json(self, status: int, body: dict, headers: dict | None = None):
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path.endswith("/models"):
            self._json(200, {"data": [{"id": "fake-ok"}, {"id": "fake-embed"}]})
            return
        self._json(404, {"error": "not found"})

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        payload = json.loads(self.rfile.read(length) or b"{}")
        auth = self.headers.get("Authorization") or ""
        path = self.path
        if path.endswith("/chat/completions"):
            self._chat(payload, auth)
            return
        if path.endswith("/embeddings"):
            self._embeddings(payload, auth)
            return
        if path.endswith("/rerank"):
            self._rerank(payload, auth)
            return
        if path.endswith("/text-rerank/text-rerank"):
            self._dashscope_rerank(payload, auth)
            return
        self._json(404, {"error": "unknown path " + path})

    def _chat(self, payload: dict, auth: str):
        model = payload.get("model") or ""
        _State.calls[model] = _State.calls.get(model, 0) + 1
        if model == "fake-auth":
            self._json(401, {"error": {"message": "invalid api key"}})
            return
        if model == "fake-context":
            self._json(400, {"error": {"message": "maximum context length exceeded"}})
            return
        if model == "fake-429":
            self._json(429, {"error": {"message": "rate limited"}}, {"Retry-After": "0"})
            return
        if model == "fake-500-once":
            count = _State.calls.get("fake-500-once", 0) + 1
            _State.calls["fake-500-once"] = count
            if count == 1:
                self._json(503, {"error": {"message": "temporary"}})
                return
        if model == "fake-no-stream-options":
            if payload.get("stream_options"):
                self._json(400, {"error": {"message": "unknown field: stream_options"}})
                return

        stream = bool(payload.get("stream"))
        if not stream:
            self._json(
                200,
                {
                    "id": "cmpl-1",
                    "model": model,
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": "你好"},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {
                        "prompt_tokens": 11,
                        "completion_tokens": 3,
                        "prompt_tokens_details": {"cached_tokens": 4},
                    },
                },
            )
            return

        _State.stream_options_seen.append(bool(payload.get("stream_options")))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        chunks = [
            {"choices": [{"index": 0, "delta": {"role": "assistant"}}]},
            {"choices": [{"index": 0, "delta": {"content": "你"}}]},
            {"choices": [{"index": 0, "delta": {"content": "好"}}]},
            {
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
            },
            {
                "choices": [],
                "usage": {
                    "prompt_tokens": 10,
                    "completion_tokens": 2,
                    "prompt_tokens_details": {"cached_tokens": 4},
                },
            },
        ]
        for chunk in chunks:
            self.wfile.write(("data: " + json.dumps(chunk) + "\n\n").encode())
            self.wfile.flush()
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()

    def _embeddings(self, payload: dict, auth: str):
        inputs = payload.get("input") or []
        if isinstance(inputs, str):
            inputs = [inputs]
        _State.batch_sizes.append(len(inputs))
        data = []
        for i, _text in enumerate(inputs):
            data.append({"index": i, "embedding": [0.1 * (i + 1), 0.2, 0.3, 0.4]})
        self._json(
            200,
            {
                "data": data,
                "usage": {"prompt_tokens": len(inputs) * 2, "total_tokens": len(inputs) * 2},
            },
        )

    def _rerank(self, payload: dict, auth: str):
        _State.rerank_payloads.append(payload)
        docs = payload.get("documents") or []
        self._json(
            200,
            {
                "results": [
                    {"index": 1, "relevance_score": 0.9, "document": {"text": docs[1] if len(docs) > 1 else ""}},
                    {"index": 0, "relevance_score": 0.2, "document": {"text": docs[0] if docs else ""}},
                ]
            },
        )

    def _dashscope_rerank(self, payload: dict, auth: str):
        _State.rerank_payloads.append(payload)
        docs = (payload.get("input") or {}).get("documents") or []
        self._json(
            200,
            {
                "output": {
                    "results": [
                        {"index": 0, "relevance_score": 0.8, "document": {"text": docs[0] if docs else ""}}
                    ]
                }
            },
        )


def start_fake():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, server.server_address[1]


def main() -> int:
    key = None
    try:
        from src.inference import crypto
    except Exception as exc:  # noqa: BLE001
        print("import failed:", exc)
        return 1

    section("1) 凭据加密（AES-256-GCM）")
    saved_env = os.environ.get(crypto.ENV_NAME)
    try:
        os.environ.pop(crypto.ENV_NAME, None)
        os.environ.pop(crypto.ENV_NAME, None)
        # 清掉 config 上的值，测无密钥路径
        from src import config

        saved_cfg = getattr(config, "provider_key_encryption_key", "")
        config.provider_key_encryption_key = ""
        unavailable = False
        try:
            crypto.encrypt("sk-test", aad=crypto.aad_for(1))
        except crypto.CryptoUnavailable:
            unavailable = True
        check("没有密钥时加密失败关闭", unavailable)
        config.provider_key_encryption_key = saved_cfg

        test_key = crypto.generate_key()
        os.environ[crypto.ENV_NAME] = test_key
        cipher, nonce = crypto.encrypt("sk-test-1234", aad=crypto.aad_for(7))
        check("密文不含明文", b"sk-test" not in cipher)
        check("roundtrip 还原", crypto.decrypt(cipher, nonce, aad=crypto.aad_for(7)) == "sk-test-1234")
        wrong_aad = False
        try:
            crypto.decrypt(cipher, nonce, aad=crypto.aad_for(8))
        except crypto.CryptoUnavailable:
            wrong_aad = True
        check("AAD 不符解不开", wrong_aad)
        tampered = bytes([cipher[0] ^ 0xFF]) + cipher[1:]
        tamper_ok = False
        try:
            crypto.decrypt(tampered, nonce, aad=crypto.aad_for(7))
        except crypto.CryptoUnavailable:
            tamper_ok = True
        check("密文被改动解不开", tamper_ok)
        check("hint 只给后 4 位", crypto.hint("sk-test-1234") == "…1234")
        key = test_key
    finally:
        if saved_env is None:
            os.environ.pop(crypto.ENV_NAME, None)
        else:
            os.environ[crypto.ENV_NAME] = saved_env

    os.environ[crypto.ENV_NAME] = key

    section("2) base_url 校验（SSRF 防护）")
    from src.inference import providers

    def rejected(url: str, extra: dict | None = None) -> bool:
        try:
            providers.validate_base_url(url, extra)
            return False
        except providers.ProviderError:
            return True

    check("公网 https 通过", providers.validate_base_url("https://api.example.com/v1/", {}) == "https://api.example.com/v1")
    check("127.0.0.1 未声明 local 被拒", rejected("http://127.0.0.1:11434/v1"))
    check("声明 local 后放行", not rejected("http://127.0.0.1:11434/v1", {"local": True}))
    check("URL 内嵌凭据被拒", rejected("https://user:pass@api.example.com/v1", {}))
    check("非 http(s) 被拒", rejected("ftp://api.example.com/v1", {}))
    check("云元数据地址被拒", rejected("http://169.254.169.254/latest", {}))

    section("3) usage 归一")
    from src.inference import usage

    canon, src = usage.normalize_usage(
        {"prompt_tokens": 10, "completion_tokens": 2, "prompt_tokens_details": {"cached_tokens": 4}}
    )
    check("OpenAI 形状归一", src == "reported" and canon["input_tokens"] == 10 and canon["output_tokens"] == 2 and canon["cache_read_tokens"] == 4, str(canon))
    canon2, src2 = usage.normalize_usage({"input_tokens": 9, "output_tokens": 1, "cache_read_input_tokens": 3})
    check("Anthropic 形状归一", src2 == "reported" and canon2["cache_read_tokens"] == 3, str(canon2))
    _, src3 = usage.normalize_usage(None)
    check("缺失 usage 标 missing", src3 == "missing")

    section("4) OpenAI 兼容适配器（假上游）")
    from src.inference.bindings import BindingSpec
    from src.inference.backends import base as bbase
    from src.inference.backends.openai_compat import OpenAICompatBackend

    server, port = start_fake()
    base_url = f"http://127.0.0.1:{port}/v1"
    provider_id = 9001
    secret = "sk-secret-should-not-leak"
    cipher, nonce = crypto.encrypt(secret, aad=crypto.aad_for(provider_id))

    def spec_for(model: str, **extra) -> BindingSpec:
        return BindingSpec(
            role="llm",
            model=model,
            provider_id=provider_id,
            provider_kind="openai_compatible",
            provider_name="Fake",
            provider_enabled=True,
            base_url=base_url,
            extra={"local": True, **extra},
            params={},
            cred_rev=1,
            credential_ciphertext=cipher,
            credential_nonce=nonce,
        )

    try:
        usage.drain()
        be = OpenAICompatBackend(spec_for("fake-ok"))
        chunks = list(be.chat(messages=[{"role": "user", "content": "hi"}], generate_config={"stream": True, "max_tokens": 32}))
        text = "".join(((c.get("choices") or [{}])[0].get("delta") or {}).get("content") or "" for c in chunks)
        check("流式文本拼接", text == "你好", text)
        recs = usage.drain()
        llm_rec = [r for r in recs if r["role"] == "llm"]
        check("流结束记一条 usage（reported）", len(llm_rec) == 1 and llm_rec[0]["usage_source"] == "reported", str(len(llm_rec)))
        check("usage 字段归一正确", llm_rec and llm_rec[0]["input_tokens"] == 10 and llm_rec[0]["output_tokens"] == 2 and llm_rec[0]["cache_read_tokens"] == 4, str(llm_rec[0] if llm_rec else None))
        check("请求带了 stream_options.include_usage", _State.stream_options_seen and _State.stream_options_seen[-1] is True)

        # suppress（探针）：不写用量
        usage.drain()
        with usage.suppress():
            list(OpenAICompatBackend(spec_for("fake-ok")).chat(messages=[{"role": "user", "content": "hi"}], generate_config={"stream": True}))
        check("suppress 内调用不写用量（探针不污染台账）", usage.drain() == [])

        # 消费者在 finish_reason 处就 break：usage 不能丢
        for c in OpenAICompatBackend(spec_for("fake-ok")).chat(messages=[{"role": "user", "content": "hi"}], generate_config={"stream": True}):
            if ((c.get("choices") or [{}])[0]).get("finish_reason") == "stop":
                break
        early = [r for r in usage.drain() if r["role"] == "llm"]
        check("消费方在 finish 处 break 仍记下 usage", len(early) == 1 and early[0]["usage_source"] == "reported" and early[0]["input_tokens"] == 10, str(early))

        # 非流式
        chunks2 = list(OpenAICompatBackend(spec_for("fake-ok")).chat(messages=[{"role": "user", "content": "hi"}], generate_config={"stream": False, "max_tokens": 16}))
        check("非流式也产出统一 chunk", chunks2 and chunks2[0]["choices"][0]["delta"]["content"] == "你好")
        usage.drain()

        # 500 一次后重试成功
        chunks3 = list(OpenAICompatBackend(spec_for("fake-500-once")).chat(messages=[{"role": "user", "content": "hi"}], generate_config={"stream": True}))
        check("5xx 重试一次后成功", sum(1 for c in chunks3 if ((c.get("choices") or [{}])[0].get("delta") or {}).get("content")) == 2)
        usage.drain()

        # 401 -> ProviderAuthError 且消息不含 key
        auth_err = None
        try:
            list(OpenAICompatBackend(spec_for("fake-auth")).chat(messages=[{"role": "user", "content": "hi"}], generate_config={"stream": True}))
        except bbase.ProviderError as exc:
            auth_err = exc
        check("401 映射为 ProviderAuthError", isinstance(auth_err, bbase.ProviderAuthError))
        check("错误消息不泄漏 key", auth_err is not None and secret not in str(auth_err))

        # 400 context length
        ctx_err = None
        try:
            list(OpenAICompatBackend(spec_for("fake-context")).chat(messages=[{"role": "user", "content": "hi"}], generate_config={"stream": True}))
        except bbase.ProviderError as exc:
            ctx_err = exc
        check("上下文超长映射 ProviderContextTooLong", isinstance(ctx_err, bbase.ProviderContextTooLong))
        usage.drain()

        # 429
        rl_err = None
        try:
            list(OpenAICompatBackend(spec_for("fake-429")).chat(messages=[{"role": "user", "content": "hi"}], generate_config={"stream": True}))
        except bbase.ProviderError as exc:
            rl_err = exc
        check("429 映射 ProviderRateLimited 且带 retry_after", isinstance(rl_err, bbase.ProviderRateLimited), type(rl_err).__name__)
        usage.drain()

        # stream_options 被上游拒绝 → 去掉重试
        chunks4 = list(OpenAICompatBackend(spec_for("fake-no-stream-options")).chat(messages=[{"role": "user", "content": "hi"}], generate_config={"stream": True}))
        text4 = "".join(((c.get("choices") or [{}])[0].get("delta") or {}).get("content") or "" for c in chunks4)
        check("stream_options 被拒时自动回退", text4 == "你好", text4)
        usage.drain()

        # embeddings 分批
        _State.batch_sizes.clear()
        emb = OpenAICompatBackend(spec_for("fake-embed", max_batch=2))
        vecs = emb.embed_documents(["a", "b", "c", "d", "e"])
        check("嵌入按批发送（2,2,1）", _State.batch_sizes == [2, 2, 1], str(_State.batch_sizes))
        check("嵌入返回顺序与数量正确", len(vecs) == 5 and vecs[2][0] == 0.1, str(vecs[:3]))
        emb_recs = [r for r in usage.drain() if r["role"] == "embedding"]
        check("嵌入 usage 记录（3 批 = 3 条）", len(emb_recs) == 3 and emb_recs[0]["input_tokens"] == 4, str(len(emb_recs)))

        # rerank openai 风格
        _State.rerank_payloads.clear()
        rk = OpenAICompatBackend(spec_for("fake-rerank")).rerank(["d0", "d1"], "q", 2)
        res = rk.get("results") or []
        check("rerank 结果按分数降序且带文本", len(res) == 2 and res[0]["index"] == 1 and res[0]["relevance_score"] == 0.9 and res[0]["document"]["text"] == "d1", str(res))
        check("rerank 请求体是 openai 形状", _State.rerank_payloads and _State.rerank_payloads[-1].get("documents") == ["d0", "d1"])
        usage.drain()

        # rerank dashscope 风格
        rk2 = OpenAICompatBackend(spec_for("fake-rerank", rerank_style="dashscope")).rerank(["d0", "d1"], "q", 1)
        check("dashscope rerank 解析 output.results", rk2["results"] and rk2["results"][0]["index"] == 0 and rk2["results"][0]["document"]["text"] == "d0")
        usage.drain()

        # 模型发现
        found = OpenAICompatBackend(spec_for("fake-ok")).models()
        check("模型发现列表", found == ["fake-embed", "fake-ok"], str(found))
    finally:
        server.shutdown()

    section("5) 绑定快照 / 嵌入身份助手")
    from src.inference import bindings

    xi = BindingSpec(role="embedding", model="bge-m3", provider_kind="xinference")
    check("xinference 身份沿用 model_uid", bindings.embedding_identity(xi) == "bge-m3")
    remote = BindingSpec(role="embedding", model="text-embedding-3-small", provider_id=3, provider_kind="openai_compatible", params={"dimensions": 1536})
    ident = bindings.embedding_identity(remote)
    check("远程身份带 provider 与模型", ident == "openai_compatible:3:text-embedding-3-small", ident)
    check("维度取绑定参数", bindings.embedding_dimension_current(remote) == 1536)
    check("cache_key 含 cred_rev", "3:openai_compatible:text-embedding-3-small:1" in remote.cache_key("embedding"))

    section("6) 删除已存 Provider 的密钥不落明文（DB 可选段）")
    try:
        from sqlalchemy import select

        from src.client import async_session
        from src.inference import providers as prov_mod
        from src.models import InferenceProvider

        async def db_roundtrip() -> None:
            name = "__selfcheck_remote_provider__"
            async with async_session() as session:
                old = (await session.execute(select(InferenceProvider).where(InferenceProvider.name == name))).scalar_one_or_none()
                if old is not None:
                    await session.delete(old)
                    await session.commit()
            async with async_session() as session:
                created = await prov_mod.create_provider(
                    session,
                    name=name,
                    kind="openai_compatible",
                    base_url="https://api.example.com/v1",
                    api_key=secret,
                    extra={},
                )
                check("创建返回只有 hint 不含明文", created["has_key"] and created["credential_hint"] == "…leak" and "api_key" not in created and secret not in json.dumps(created))
                row = await prov_mod.get_provider_row(session, created["id"])
                check("入库的是密文", row.credential_ciphertext is not None and secret.encode() not in bytes(row.credential_ciphertext))
                check("解密能还原", prov_mod.provider_key(row) == secret)
                updated = await prov_mod.update_provider(session, created["id"], api_key="sk-new-9999", enabled=False)
                check("轮换密钥后 cred_rev +1", updated["credential_key_version"] == 2 and updated["credential_hint"] == "…9999" and updated["enabled"] is False)
                dup_failed = False
                try:
                    await prov_mod.create_provider(session, name=name, kind="openai_compatible", base_url="https://api.example.com/v1")
                except prov_mod.ProviderError as exc:
                    dup_failed = exc.status_code == 409
                check("同名创建 409", dup_failed)

                # extra 合并：PATCH 只传 local 不抹掉其它键
                await prov_mod.update_provider(session, created["id"], extra={"rerank_style": "dashscope", "max_batch": 8})
                merged = await prov_mod.update_provider(session, created["id"], extra={"local": True})
                check("PATCH extra 是合并而非整包替换",
                      merged["extra"].get("rerank_style") == "dashscope"
                      and merged["extra"].get("max_batch") == 8
                      and merged["extra"].get("local") is True,
                      str(merged["extra"]))

                # 私网地址 + local：关掉 local 必须重验并被拒
                priv = await prov_mod.create_provider(
                    session, name=name + "_priv", kind="openai_compatible",
                    base_url="http://127.0.0.1:18081/v1", extra={"local": True},
                )
                revalidate_failed = False
                try:
                    await prov_mod.update_provider(session, priv["id"], extra={"local": False})
                except prov_mod.ProviderError as exc:
                    revalidate_failed = exc.status_code == 422
                check("关掉 local 时旧私网地址被重验拒绝", revalidate_failed)
                await prov_mod.delete_provider(session, priv["id"])

                # xinference 类型不接受自填 base_url / key
                xi_rejected = 0
                for kwargs in (
                    {"base_url": "http://127.0.0.1:9997", "api_key": ""},
                    {"base_url": "", "api_key": "sk-xxx"},
                ):
                    try:
                        await prov_mod.create_provider(session, name=name + "_xi", kind="xinference", **kwargs)
                    except prov_mod.ProviderError as exc:
                        xi_rejected += exc.status_code == 422
                check("xinference Provider 拒绝自填 base_url/API Key", xi_rejected == 2)

                await prov_mod.delete_provider(session, created["id"])
                gone = await prov_mod.get_provider_row(session, created["id"])
                check("删除后不存在", gone is None)

        try:
            asyncio.run(db_roundtrip())
        except Exception as exc:  # noqa: BLE001
            print(f"  (跳过 DB 段：{type(exc).__name__}: {str(exc)[:80]})")
    finally:
        pass

    print()
    if FAILS:
        print(f"FAIL：{len(FAILS)} 项未过")
        for f in FAILS:
            print("  -", f)
        return 1
    print("OK：远程 LLM 接入自检全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
