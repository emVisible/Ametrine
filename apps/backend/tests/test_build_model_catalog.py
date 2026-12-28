"""Build 可用模型目录、默认模型与模型变体（variant）测试。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from src.build import build_models, gateway
from src.build.service import BuildService
from src.inference import bindings, controller as inference_controller, providers
from src.inference.bindings import BindingSpec
from src.inference.dto import BuildCatalogIn


def _spec(models: list[dict]) -> BindingSpec:
    return BindingSpec(
        role="build",
        model="m-default",
        model_name="Default",
        provider_id=1,
        provider_name="P1",
        provider_kind="openai_compatible",
        base_url="https://p.example/v1",
        params={"models": models},
    )


def test_build_catalog_candidates_default_and_variants():
    spec = _spec(
        [
            {
                "model": "m-other",
                "provider_id": 1,
                "name": "Other",
                "variants": [
                    {"id": "fast", "reasoning_effort": "low"},
                    {"id": "deep", "reasoning_effort": "max", "body": {"service_tier": "flex"}},
                ],
                "default_variant": "deep",
            },
            {
                "model": "m-default",
                "provider_id": 1,
                "name": "Default",
                "variants": [],
                "default_variant": "",
            },
        ]
    )
    candidates = asyncio.run(build_models.candidates_for_spec(None, spec))
    assert [candidate.model for candidate in candidates] == ["m-other", "m-default"]
    default = next(candidate for candidate in candidates if candidate.is_primary)
    assert default.model == "m-default"

    # 没指定会话模型时跟随管理员默认模型，而不是目录第一项。
    selected, _chain = build_models.select_chain(candidates, None)
    assert selected.model == "m-default"
    selected_other, chain = build_models.select_chain(candidates, "m-other")
    assert selected_other.model == "m-other"
    assert chain[0].model == "m-other"

    fast = asyncio.run(
        build_models.resolve_chain_with_meta(None, spec, {"variant": "fast"}, "m-other")
    )
    assert fast.variant == {"id": "fast", "reasoning_effort": "low"}
    fallback_default = asyncio.run(
        build_models.resolve_chain_with_meta(None, spec, {}, "m-other")
    )
    assert fallback_default.variant == {
        "id": "deep",
        "reasoning_effort": "max",
        "body": {"service_tier": "flex"},
    }
    unknown = asyncio.run(
        build_models.resolve_chain_with_meta(None, spec, {"variant": "bogus"}, "m-other")
    )
    assert unknown.variant["id"] == "deep"
    plain = asyncio.run(
        build_models.resolve_chain_with_meta(None, spec, {"variant": "fast"}, "m-default")
    )
    assert plain.variant is None


def test_catalog_normalization_rejects_bad_entries():
    with pytest.raises(ValueError):
        build_models.normalize_catalog_models([])
    with pytest.raises(ValueError):
        build_models.normalize_catalog_models(
            [{"model": "a"}, {"model": "a"}]
        )
    with pytest.raises(ValueError):
        build_models.normalize_catalog_models(
            [{"model": "a", "variants": [{"id": "x"}, {"id": "x"}]}]
        )
    with pytest.raises(ValueError):
        build_models.normalize_catalog_models(
            [{"model": "a", "variants": [{"id": "fast"}], "default_variant": "missing"}]
        )
    with pytest.raises(ValueError):
        build_models.normalize_catalog_models(
            [{"model": "a", "variants": [{"id": "bad id"}]}]
        )
    normalized = build_models.normalize_catalog_models(
        [
            {
                "model": "a",
                "name": "",
                "variants": [{"id": "high", "reasoning_effort": "high"}],
                "default_variant": "high",
            }
        ]
    )
    assert normalized == [
        {
            "model": "a",
            "provider_id": None,
            "name": "a",
            "variants": [{"id": "high", "reasoning_effort": "high"}],
            "default_variant": "high",
        }
    ]


def test_gateway_applies_variant_to_upstream_payload():
    spec = BindingSpec(
        role="build",
        model="m1",
        provider_kind="openai_compatible",
        base_url="https://p.example/v1",
    )
    body = {
        "messages": [{"role": "user", "content": "hi"}],
        "tools": [{"type": "function", "function": {"name": "t"}}],
        "reasoning_effort": "low",
        "temperature": 0.1,
    }
    variant = {
        "id": "deep",
        "reasoning_effort": "max",
        "body": {
            "service_tier": "flex",
            "temperature": 0.3,
            "model": "hijack",
            "messages": [],
            "tools": [],
        },
    }
    payload = gateway._upstream_payload_variants(
        body, spec, reasoning_effort="medium", variant=variant
    )[0]
    assert payload["reasoning_effort"] == "max"
    assert payload["service_tier"] == "flex"
    assert payload["temperature"] == 0.3
    # 变体不能改写请求的身份/消息/工具结构
    assert payload["model"] == "m1"
    assert payload["messages"] == body["messages"]
    assert payload["tools"] == body["tools"]


def test_put_build_models_route_saves_catalog_and_requires_degraded_ack(monkeypatch):
    provider = SimpleNamespace(
        id=23,
        name="OpenCode Go",
        kind="opencode_go",
        base_url=providers.OPENCODE_GO_BASE_URL,
        extra={},
        enabled=True,
    )
    captured: dict = {}
    old_spec = BindingSpec(
        role="build",
        model="old-model",
        provider_id=7,
        provider_name="Other",
        provider_kind="openai_compatible",
        params={"fallback": ["legacy"], "context_window": 12345},
    )

    async def fake_get_provider(db, pid):
        return provider if int(pid) == 23 else None

    async def fake_set_binding(db, role, model, model_name="", **kwargs):
        captured.update({"role": role, "model": model, "name": model_name, **kwargs})
        return {"build": model}

    async def fake_list(db):
        return {"bound": True, "default_model": "glm-5.4", "models": []}

    async def fake_reset(reason: str) -> int:
        captured["reset_reason"] = reason
        return 0

    async def fake_fresh(db):
        return {}

    monkeypatch.setattr(inference_controller, "_fresh_bindings", fake_fresh)
    monkeypatch.setattr(providers, "get_provider_row", fake_get_provider)
    monkeypatch.setattr(bindings, "current_mode", lambda: "remote")
    monkeypatch.setattr(bindings, "current_spec", lambda role: old_spec if role == "build" else None)
    monkeypatch.setattr(bindings, "set_binding", fake_set_binding)
    monkeypatch.setattr(build_models, "list_build_models", fake_list)
    monkeypatch.setattr(inference_controller, "_reset_idle_build_runtimes", fake_reset)
    user = SimpleNamespace(id=1, role_id=3, tenant_id=1)

    payload = BuildCatalogIn(
        default_model="glm-5.4",
        models=[
            {
                "provider_id": 23,
                "model": "glm-5.4",
                "name": "GLM 5.4",
                "variants": [
                    {"id": "high", "reasoning_effort": "high"},
                    {"id": "max", "reasoning_effort": "max", "body": {"service_tier": "flex"}},
                ],
                "default_variant": "max",
            },
            {"provider_id": 23, "model": "hy4", "variants": [], "default_variant": ""},
        ],
    )
    # 旧默认模型不是降级 provider：切换为 OpenCode Go 默认需要显式确认。
    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            inference_controller.put_build_models(payload, db=object(), current_user=user)
        )
    assert exc.value.status_code == 422
    assert captured == {}

    payload.acknowledge_degraded = True
    result = asyncio.run(
        inference_controller.put_build_models(payload, db=object(), current_user=user)
    )
    assert result["default_model"] == "glm-5.4"
    assert captured["role"] == "build"
    assert captured["model"] == "glm-5.4"
    assert captured["name"] == "GLM 5.4"
    assert captured["provider_id"] == 23
    params = captured["params"]
    # 旧默认的元数据/fallback 不带到新默认上，目录成为模型选择的唯一来源。
    assert "fallback" not in params and "context_window" not in params
    assert [item["model"] for item in params["models"]] == ["glm-5.4", "hy4"]
    assert params["models"][0]["variants"][1] == {
        "id": "max",
        "reasoning_effort": "max",
        "body": {"service_tier": "flex"},
    }
    assert params["models"][0]["default_variant"] == "max"
    assert "reset_reason" in captured


def test_put_build_models_route_rejects_default_not_in_catalog(monkeypatch):
    async def fake_fresh(db):
        return {}

    monkeypatch.setattr(inference_controller, "_fresh_bindings", fake_fresh)
    monkeypatch.setattr(bindings, "current_mode", lambda: "remote")
    user = SimpleNamespace(id=1, role_id=3, tenant_id=1)
    payload = BuildCatalogIn(
        default_model="missing",
        models=[{"provider_id": 23, "model": "glm-5.4"}],
    )

    async def no_provider(db, pid):
        raise AssertionError("默认模型校验应先于 provider 解析失败")

    monkeypatch.setattr(providers, "get_provider_row", no_provider)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            inference_controller.put_build_models(payload, db=object(), current_user=user)
        )
    assert exc.value.status_code == 422
    assert "默认模型" in exc.value.detail


def test_session_model_variant_validation_and_model_switch_clears(monkeypatch):
    row = SimpleNamespace(
        id="11111111-1111-1111-1111-111111111111",
        user_id=7,
        workspace_id="22222222-2222-2222-2222-222222222222",
        title="s",
        kind="build",
        preset="standard",
        status="idle",
        model="m1",
        meta={"variant": "high"},
        created_at=None,
        updated_at=None,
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
        "default_model": "m1",
        "models": [
            {
                "id": "m1",
                "variants": [{"id": "high"}, {"id": "low"}],
                "default_variant": "high",
            },
            {"id": "m2", "variants": [{"id": "fast"}], "default_variant": "fast"},
        ],
    }

    async def fake_list(db):
        return info

    monkeypatch.setattr(build_models, "list_build_models", fake_list)
    service = BuildService(_Db())
    user = SimpleNamespace(id=7, tenant_id=1)

    updated, changed = asyncio.run(
        service.update_session_model(user, row.id, variant="low")
    )
    assert changed is True and updated.meta["variant"] == "low"

    with pytest.raises(HTTPException) as exc:
        asyncio.run(service.update_session_model(user, row.id, variant="bogus"))
    assert exc.value.status_code == 422

    # 只换模型：旧模型变体不再适用，自动清空回落到新模型默认。
    switched, changed2 = asyncio.run(
        service.update_session_model(user, row.id, model="m2")
    )
    assert changed2 is True
    assert switched.model == "m2"
    assert switched.meta["variant"] == ""
    assert BuildService.serialize_session(switched)["variant"] == ""

    # 同时切换模型与变体：按新模型校验。
    both, changed3 = asyncio.run(
        service.update_session_model(user, row.id, model="m1", variant="high")
    )
    assert changed3 is True and both.meta["variant"] == "high"


def test_build_catalog_routes_registered():
    from main import app

    paths = app.openapi()["paths"]
    assert "get" in paths["/api/inference/build-models"]
    assert "put" in paths["/api/inference/build-models"]
