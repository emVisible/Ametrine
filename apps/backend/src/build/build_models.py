"""Build 模型元数据、候选链（主绑定 + 手动 fallback）与每会话模型/effort 解析。

元数据从 provider/model 配置（binding params / provider extra.model_info）或模型发现结果读取；
只有拿不到时才使用可配置的保守默认值，不再硬编码 131072/8192。
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field, replace
from typing import Any, Optional
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from src.inference import bindings

DEFAULT_CONTEXT_WINDOW = 32768
DEFAULT_MAX_TOKENS = 4096
EFFORT_VALUES: tuple[str, ...] = ("minimal", "low", "medium", "high")
EFFORTS: tuple[str, ...] = ("",) + EFFORT_VALUES
_VARIANT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$")
_VARIANT_EFFORT_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
_CATALOG_KEYS = {"models", "fallback"}


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value > 0 else default


def fallback_max() -> int:
    raw = os.environ.get("AMETRINE_BUILD_FALLBACK_MAX")
    if raw is None:
        return 2
    try:
        value = int(raw)
    except ValueError:
        return 2
    return max(0, min(value, 8))


def normalize_effort(value: Any) -> Optional[str]:
    text = str(value or "").strip().lower()
    if text in EFFORT_VALUES:
        return text
    return None


def _as_positive_int(value: Any) -> Optional[int]:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _as_bool(value: Any) -> Optional[bool]:
    if isinstance(value, bool):
        return value
    # 模型发现常见嵌套形状：capabilities.tools = {"supported": true}
    if isinstance(value, dict) and "supported" in value:
        return _as_bool(value.get("supported"))
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("true", "yes", "1"):
            return True
        if low in ("false", "no", "0"):
            return False
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    return None


def _has_image(value: Any) -> Optional[bool]:
    if isinstance(value, str):
        tokens = [part.strip().lower() for part in value.replace("|", ",").split(",")]
        if "image" in tokens or "vision" in tokens:
            return True
    if isinstance(value, (list, tuple, set)):
        for item in value:
            if str(item).strip().lower() in ("image", "vision"):
                return True
        return False if value else None
    return None


_CAPABILITY_ALIASES: dict[str, tuple[str, ...]] = {
    "vision": ("vision", "image", "images", "supports_vision", "input_modalities", "modalities"),
    "reasoning": ("reasoning", "reason", "supports_reasoning"),
    "native_tools": ("native_tools", "tools", "tool_calls", "supports_tools"),
}


def _capability_flag(layer: dict[str, Any], key: str) -> Optional[bool]:
    caps = layer.get("capabilities")
    if not isinstance(caps, dict):
        return None
    for alias in _CAPABILITY_ALIASES.get(key, (key,)):
        if alias in caps:
            flag = _as_bool(caps.get(alias))
            if flag is not None:
                return flag
    return None


def _per_model_meta(container: Any, model: str) -> dict[str, Any]:
    if not isinstance(container, dict):
        return {}
    for key in ("model_info", "models_info", "model_metadata", "models"):
        table = container.get(key)
        if isinstance(table, dict):
            entry = table.get(model)
            if isinstance(entry, dict):
                return entry
    return {}


def metadata_from_layers(
    layers: list[dict[str, Any]],
    *,
    native_default: bool = True,
) -> dict[str, Any]:
    """按优先级（高→低）合并若干元数据层。"""
    context_window: Optional[int] = None
    max_tokens: Optional[int] = None
    vision: Optional[bool] = None
    reasoning: Optional[bool] = None
    native_tools: Optional[bool] = None
    for layer in layers:
        if not layer:
            continue
        if context_window is None:
            for key in (
                "context_window",
                "contextWindow",
                "context_length",
                "max_context_length",
                "context_size",
                "max_model_len",
            ):
                context_window = _as_positive_int(layer.get(key))
                if context_window is not None:
                    break
        if max_tokens is None:
            for key in (
                "max_tokens",
                "maxTokens",
                "max_output_tokens",
                "max_completion_tokens",
            ):
                max_tokens = _as_positive_int(layer.get(key))
                if max_tokens is not None:
                    break
        if vision is None:
            vision = _as_bool(layer.get("vision"))
            if vision is None:
                vision = _as_bool(layer.get("supports_vision"))
            if vision is None:
                vision = _as_bool(layer.get("supportsVision"))
            if vision is None:
                vision = _capability_flag(layer, "vision")
            if vision is None:
                for key in ("input", "modalities", "input_modalities"):
                    if key in layer:
                        vision = _has_image(layer.get(key))
                        if vision is not None:
                            break
        if reasoning is None:
            reasoning = _as_bool(layer.get("reasoning"))
            if reasoning is None:
                reasoning = _as_bool(layer.get("supports_reasoning"))
            if reasoning is None:
                reasoning = _as_bool(layer.get("supportsReasoning"))
            if reasoning is None:
                reasoning = _capability_flag(layer, "reasoning")
        if native_tools is None:
            native_tools = _as_bool(layer.get("native_tools"))
            if native_tools is None:
                native_tools = _as_bool(layer.get("supports_tools"))
            if native_tools is None:
                native_tools = _as_bool(layer.get("supportsTools"))
            if native_tools is None:
                native_tools = _capability_flag(layer, "native_tools")
    return {
        "context_window": context_window
        or _env_int("AMETRINE_BUILD_DEFAULT_CONTEXT_WINDOW", DEFAULT_CONTEXT_WINDOW),
        "max_tokens": max_tokens
        or _env_int("AMETRINE_BUILD_DEFAULT_MAX_TOKENS", DEFAULT_MAX_TOKENS),
        "vision": bool(vision),
        "reasoning": bool(reasoning),
        "native_tools": native_default if native_tools is None else bool(native_tools),
    }


def _is_opencode_go(spec: bindings.BindingSpec) -> bool:
    from src.inference import providers  # noqa: PLC0415

    return providers.is_opencode_go_target(spec.provider_kind, spec.base_url or "")


def metadata_for_spec(
    spec: Optional[bindings.BindingSpec],
    model: Optional[str] = None,
    *,
    overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """读取模型元数据：fallback 条目覆盖 > binding params > provider extra > 默认值。"""
    if spec is None:
        return metadata_from_layers([])
    target_model = model or spec.model
    params = dict(spec.params or {})
    extra = dict(spec.extra or {})
    layers: list[dict[str, Any]] = []
    if overrides:
        layers.append(dict(overrides))
    layers.append(_per_model_meta(params, target_model))
    layers.append(params)
    layers.append(_per_model_meta(extra, target_model))
    layers.append(extra)
    meta = metadata_from_layers(layers, native_default=not _is_opencode_go(spec))
    if _is_opencode_go(spec):
        # OpenCode Go 网关先尝试原生工具历史、上游拒绝时再降级为文本；
        # 元数据保守标记为非原生，避免管理台/overlay 误以为可直接回放 native tool_calls。
        meta["native_tools"] = False
    return meta


@dataclass(frozen=True)
class BuildTarget:
    spec: bindings.BindingSpec
    model: str
    metadata: dict[str, Any]
    degraded: bool
    degraded_reason: str
    is_primary: bool
    provider_id: Optional[int]
    provider_name: str
    provider_kind: str
    variants: list[dict[str, Any]] = field(default_factory=list)
    default_variant: str = ""

    def public(self) -> dict[str, Any]:
        return {
            "id": self.model,
            "model": self.model,
            "name": self.spec.model_name or self.model,
            "provider_id": self.provider_id,
            "provider_name": self.provider_name,
            "provider_kind": self.provider_kind,
            "is_primary": self.is_primary,
            "degraded": self.degraded,
            "degraded_reason": self.degraded_reason,
            "metadata": dict(self.metadata),
            "variants": [dict(item) for item in self.variants],
            "default_variant": self.default_variant,
        }


@dataclass(frozen=True)
class BuildChain:
    selected: BuildTarget
    chain: list[BuildTarget]
    candidates: list[BuildTarget]
    reasoning_effort: Optional[str] = None
    variant: Optional[dict[str, Any]] = None


def normalize_variants(raw: Any) -> list[dict[str, Any]]:
    """校验并归一化模型变体（OpenCode 风格的命名请求预设）。"""
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError("variants 必须是数组")
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("variant 必须是对象")
        vid = str(item.get("id") or "").strip()
        if not _VARIANT_ID_RE.match(vid):
            raise ValueError(f"variant id 不合法：{vid!r}")
        if vid in seen:
            raise ValueError(f"variant id 重复：{vid}")
        seen.add(vid)
        entry: dict[str, Any] = {"id": vid}
        effort = item.get("reasoning_effort")
        if effort is not None:
            text = str(effort).strip()
            if text:
                if not _VARIANT_EFFORT_RE.match(text):
                    raise ValueError(f"variant reasoning_effort 不合法：{text!r}")
                entry["reasoning_effort"] = text
        body = item.get("body")
        if body is not None:
            if not isinstance(body, dict):
                raise ValueError("variant.body 必须是对象")
            if len(json.dumps(body, ensure_ascii=False)) > 4000:
                raise ValueError("variant.body 过大")
            entry["body"] = dict(body)
        out.append(entry)
    return out


def normalize_catalog_models(raw: Any) -> list[dict[str, Any]]:
    """校验 Build 可用模型目录（至少一个模型；模型 id 在目录内唯一）。"""
    if not isinstance(raw, list) or not raw:
        raise ValueError("models 至少需要一个模型")
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("models 的每一项必须是对象")
        model = str(item.get("model") or item.get("id") or "").strip()
        if not model:
            raise ValueError("model 不能为空")
        if len(model) > 160:
            raise ValueError("model 最长 160 字符")
        if model in seen:
            raise ValueError(f"模型重复：{model}")
        seen.add(model)
        provider_raw = item.get("provider_id")
        provider_id: Optional[int] = None
        if provider_raw is not None and provider_raw != "":
            if isinstance(provider_raw, bool):
                raise ValueError("provider_id 必须是整数")
            try:
                provider_id = int(provider_raw)
            except (TypeError, ValueError) as exc:
                raise ValueError("provider_id 必须是整数") from exc
        variants = normalize_variants(item.get("variants"))
        variant_ids = {variant["id"] for variant in variants}
        default_variant = str(item.get("default_variant") or "").strip()
        if default_variant and default_variant not in variant_ids:
            raise ValueError(f"default_variant 不在 variants 中：{default_variant}")
        name = str(item.get("name") or "").strip()[:160] or model
        out.append(
            {
                "model": model,
                "provider_id": provider_id,
                "name": name,
                "variants": variants,
                "default_variant": default_variant,
            }
        )
    return out


def catalog_entries(spec: bindings.BindingSpec) -> list[dict[str, Any]]:
    raw = (spec.params or {}).get("models")
    if not isinstance(raw, list) or not raw:
        return []
    try:
        return normalize_catalog_models(raw)
    except ValueError:
        return []


def resolve_variant(target: BuildTarget, name: Optional[str]) -> Optional[dict[str, Any]]:
    """按会话选择或模型默认选择变体；未知/失效选择退回模型默认。"""
    variants = target.variants or []
    if not variants:
        return None
    wanted = str(name or "").strip()
    if wanted:
        for variant in variants:
            if variant.get("id") == wanted:
                return dict(variant)
    default_id = str(target.default_variant or "").strip()
    if default_id:
        for variant in variants:
            if variant.get("id") == default_id:
                return dict(variant)
    return None


def primary_target(spec: bindings.BindingSpec) -> BuildTarget:
    degraded, reason = bindings.degraded_info("build", spec)
    return BuildTarget(
        spec=spec,
        model=spec.model,
        metadata=metadata_for_spec(spec, spec.model),
        degraded=degraded,
        degraded_reason=reason,
        is_primary=True,
        provider_id=spec.provider_id,
        provider_name=spec.provider_name,
        provider_kind=spec.provider_kind,
    )


def _spec_from_provider_row(
    row: Any, model: str, *, params: dict[str, Any] | None = None
) -> bindings.BindingSpec:
    cipher = getattr(row, "credential_ciphertext", None)
    nonce = getattr(row, "credential_nonce", None)
    return bindings.BindingSpec(
        role="build",
        model=model,
        model_name="",
        provider_id=int(row.id),
        provider_name=row.name or "",
        provider_kind=row.kind or "xinference",
        provider_enabled=bool(getattr(row, "enabled", True)),
        base_url=row.base_url or "",
        extra=dict(row.extra or {}),
        params=dict(params or {}),
        cred_rev=int(getattr(row, "credential_key_version", 1) or 1),
        credential_ciphertext=bytes(cipher) if cipher is not None else None,
        credential_nonce=bytes(nonce) if nonce is not None else None,
    )


def _fallback_entries(spec: bindings.BindingSpec) -> list[dict[str, Any]]:
    raw = (spec.params or {}).get("fallback")
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw:
        if isinstance(item, str) and item.strip():
            out.append({"model": item.strip()})
        elif isinstance(item, dict):
            model = str(item.get("model") or "").strip()
            if model:
                out.append(dict(item))
    return out


def _target_for_variant(
    variant: bindings.BindingSpec,
    model: str,
    entry: dict[str, Any],
    *,
    is_primary: bool,
) -> BuildTarget:
    metadata = metadata_for_spec(variant, model, overrides=entry)
    degraded, reason = bindings.degraded_info("build", variant)
    return BuildTarget(
        spec=variant,
        model=model,
        metadata=metadata,
        degraded=degraded,
        degraded_reason=reason,
        is_primary=is_primary,
        provider_id=variant.provider_id,
        provider_name=variant.provider_name,
        provider_kind=variant.provider_kind,
    )


async def candidates_for_spec(
    db: AsyncSession, spec: bindings.BindingSpec, *, allow_db: bool = True
) -> list[BuildTarget]:
    entries = catalog_entries(spec)
    if entries:
        from src.models import InferenceProvider  # noqa: PLC0415

        targets: list[BuildTarget] = []
        seen: set[tuple[Optional[int], str]] = set()
        for entry in entries:
            model = entry["model"]
            entry_provider_id = entry.get("provider_id")
            same_provider = entry_provider_id is None or (
                spec.provider_id is not None and int(entry_provider_id) == int(spec.provider_id)
            )
            if same_provider:
                variant = replace(
                    spec, model=model, model_name=entry.get("name") or model
                )
            else:
                if not allow_db or db is None:
                    continue
                try:
                    row = await db.get(InferenceProvider, int(entry_provider_id))
                except Exception:  # noqa: BLE001
                    row = None
                if row is None or not bool(getattr(row, "enabled", True)):
                    continue
                variant = replace(
                    _spec_from_provider_row(row, model),
                    model_name=entry.get("name") or model,
                )
            degraded, reason = bindings.degraded_info("build", variant)
            target = BuildTarget(
                spec=variant,
                model=model,
                metadata=metadata_for_spec(variant, model),
                degraded=degraded,
                degraded_reason=reason,
                is_primary=(
                    variant.provider_id == spec.provider_id and model == spec.model
                ),
                provider_id=variant.provider_id,
                provider_name=variant.provider_name,
                provider_kind=variant.provider_kind,
                variants=list(entry.get("variants") or []),
                default_variant=str(entry.get("default_variant") or ""),
            )
            key = (target.provider_id, target.model)
            if key in seen:
                continue
            seen.add(key)
            targets.append(target)
        if targets:
            return targets

    primary = primary_target(spec)
    targets = [primary]
    seen = {(primary.provider_id, primary.model)}
    from src.models import InferenceProvider  # noqa: PLC0415

    for entry in _fallback_entries(spec):
        model = str(entry.get("model") or "").strip()
        if not model:
            continue
        entry_provider_id = entry.get("provider_id")
        if (
            entry_provider_id is not None
            and spec.provider_id is not None
            and int(entry_provider_id) == int(spec.provider_id)
        ):
            entry_provider_id = None
        if entry_provider_id is None:
            variant = replace(spec, model=model, model_name=entry.get("model_name") or model)
            target = _target_for_variant(variant, model, entry, is_primary=False)
        else:
            if not allow_db or db is None:
                continue
            try:
                row = await db.get(InferenceProvider, int(entry_provider_id))
            except Exception:  # noqa: BLE001
                row = None
            if row is None or not bool(getattr(row, "enabled", True)):
                continue
            params = dict(entry.get("params") or {})
            variant = _spec_from_provider_row(row, model, params=params)
            target = _target_for_variant(variant, model, entry, is_primary=False)
        key = (target.provider_id, target.model)
        if key in seen:
            continue
        seen.add(key)
        targets.append(target)
    return targets


def select_chain(
    candidates: list[BuildTarget],
    session_model: Optional[str],
    max_fallbacks: Optional[int] = None,
) -> tuple[BuildTarget, list[BuildTarget]]:
    if not candidates:
        raise ValueError("no build candidates")
    primary = next((candidate for candidate in candidates if candidate.is_primary), candidates[0])
    selected = primary
    if session_model:
        for candidate in candidates:
            if candidate.model == session_model:
                selected = candidate
                break
    limit = fallback_max() if max_fallbacks is None else max(0, max_fallbacks)
    rest = [candidate for candidate in candidates if candidate is not selected]
    return selected, [selected] + rest[:limit]


def _session_effort(meta: dict[str, Any] | None) -> Optional[str]:
    """None = 会话没有设置（沿用请求原值）；"" = 显式清空；其余为合法 effort。"""
    if not isinstance(meta, dict) or "reasoning_effort" not in meta:
        return None
    raw = meta.get("reasoning_effort")
    text = str(raw or "").strip().lower()
    if not text:
        return ""
    return normalize_effort(text)


async def resolve_chain_with_meta(
    db: AsyncSession,
    spec: bindings.BindingSpec,
    session_meta: dict[str, Any] | None,
    session_model: Optional[str],
) -> BuildChain:
    candidates = await candidates_for_spec(db, spec)
    selected, chain = select_chain(candidates, session_model)
    raw_variant = session_meta.get("variant") if isinstance(session_meta, dict) else None
    variant_name = str(raw_variant).strip() if isinstance(raw_variant, str) else None
    return BuildChain(
        selected=selected,
        chain=chain,
        candidates=candidates,
        reasoning_effort=_session_effort(session_meta),
        variant=resolve_variant(selected, variant_name),
    )


async def resolve_chain_for_session_id(
    spec: bindings.BindingSpec, session_id: Optional[str]
) -> BuildChain:
    """网关用：读会话 meta/model 并组装候选链；任何 DB 问题都退回主绑定单点。"""
    from src.client import async_session  # noqa: PLC0415
    from src.middleware.logger import config_logger  # noqa: PLC0415
    from src.models import BuildSession  # noqa: PLC0415

    if session_id:
        try:
            sid = UUID(str(session_id))
        except ValueError:
            sid = None
        if sid is not None:
            try:
                async with async_session() as db:
                    row = await db.get(BuildSession, sid)
                    meta = dict(getattr(row, "meta", None) or {}) if row else {}
                    session_model = getattr(row, "model", None) if row else None
                    return await resolve_chain_with_meta(db, spec, meta, session_model)
            except Exception as exc:  # noqa: BLE001
                config_logger.warning(
                    "build fallback chain load failed for %s: %s", session_id, exc
                )
    primary = primary_target(spec)
    return BuildChain(selected=primary, chain=[primary], candidates=[primary])


async def list_build_models(db: AsyncSession) -> dict[str, Any]:
    spec = bindings.current_spec("build")
    if spec is None:
        return {
            "bound": False,
            "degraded": False,
            "degraded_reason": "",
            "default_model": "",
            "models": [],
            "efforts": list(EFFORTS),
            "metadata": metadata_from_layers([]),
        }
    candidates = await candidates_for_spec(db, spec)
    primary = next((candidate for candidate in candidates if candidate.is_primary), candidates[0])
    return {
        "bound": True,
        "degraded": primary.degraded,
        "degraded_reason": primary.degraded_reason,
        "default_model": primary.model,
        "models": [candidate.public() for candidate in candidates],
        "efforts": list(EFFORTS),
        "metadata": dict(primary.metadata),
    }


async def available_model_ids(db: AsyncSession) -> list[str]:
    info = await list_build_models(db)
    return [item["id"] for item in info.get("models") or []]


def overlay_model_config(
    spec: Optional[bindings.BindingSpec],
    target: Optional[BuildTarget] = None,
) -> dict[str, Any]:
    """生成 dsh overlay 的单条模型配置：元数据来自所选模型（而非硬编码）。"""
    if target is None and spec is not None:
        target = primary_target(spec)
    if target is not None:
        metadata = dict(target.metadata)
        model_id = target.model or spec.model
        name = target.spec.model_name or target.model or model_id
        degraded = target.degraded
    else:
        metadata = metadata_from_layers([])
        model_id = "ametrine-build"
        name = "Ametrine Build"
        degraded = False
    return {
        "id": model_id,
        "name": name,
        "context_window": metadata["context_window"],
        "max_tokens": metadata["max_tokens"],
        "vision": metadata["vision"],
        "reasoning": metadata["reasoning"],
        "native_tools": metadata["native_tools"],
        "degraded": degraded,
    }


def default_overlay_config() -> dict[str, Any]:
    spec = bindings.current_spec("build")
    config = overlay_model_config(spec)
    return {
        "model": config["id"],
        "context_window": config["context_window"],
        "max_tokens": config["max_tokens"],
        "vision": config["vision"],
        "reasoning": config["reasoning"],
        "native_tools": config["native_tools"],
    }
