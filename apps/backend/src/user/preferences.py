"""用户级回答偏好：结构化字段 + 极短自由补充。

这里只负责「用户默认怎么被回答」，不承载 Amy 的身份、价值或记忆。
运行时渲染成低权威的 user-context 文本块，绝不拼进 system 消息。
"""

from __future__ import annotations

from hashlib import sha256
import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

EXTRA_MAX_CHARS = 500
CUSTOM_MEMORY_MAX_CHARS = 500


class MemoryInjectionPreferences(BaseModel):
    """User-tunable default for how the companion uses memory in conversation."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    style: Literal["warm", "concise", "narrative", "custom"] = "warm"
    proactive_mentions: bool = True
    sensitive_default: Literal["avoid", "acknowledge", "ask"] = "ask"
    custom: str = Field(default="", max_length=CUSTOM_MEMORY_MAX_CHARS)


class MemoryPreferences(BaseModel):
    model_config = ConfigDict(extra="ignore")

    auto_maintenance: bool = True
    auto_accept_hours: int = Field(default=72, ge=0, le=720)
    llm_extraction: bool = True
    daily_llm_limit: int = Field(default=20, ge=0, le=1000)
    graph_recall: bool = True
    semantic_recall: bool = True
    remote_embedding_allowed: bool = True
    injection: MemoryInjectionPreferences = Field(default_factory=MemoryInjectionPreferences)


class AmyDefaultScope(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    mode: Literal["auto", "explicit"] = "auto"
    sources: list[dict[str, str]] = Field(default_factory=list, max_length=50)


class AmyDefaults(BaseModel):
    model_config = ConfigDict(extra="ignore")

    knowledge_default_enabled: bool = False
    knowledge_default_scope: AmyDefaultScope = Field(default_factory=AmyDefaultScope)


class AgentUserPreferences(BaseModel):
    """用户级 Amy 模式偏好；是否允许覆盖全局策略由管理员策略决定。"""

    model_config = ConfigDict(extra="ignore")

    mode: Literal["agent", "chat"] | None = None


def normalize_agent_preferences(raw: Any) -> dict[str, Any]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("preferences.agent 必须是对象")
    data = AgentUserPreferences.model_validate(raw).model_dump(exclude_none=True)
    return data


def normalize_memory_preferences(raw: Any) -> dict[str, Any]:
    if raw is None:
        return MemoryPreferences().model_dump()
    if not isinstance(raw, dict):
        raise ValueError("preferences.memory 必须是对象")
    data = MemoryPreferences.model_validate(raw).model_dump()
    injected = data.get("injection") or {}
    # Normalize custom source pairs with field validation and dedupe.
    return data


def normalize_amy_defaults(raw: Any) -> dict[str, Any]:
    if raw is None:
        return AmyDefaults().model_dump()
    if not isinstance(raw, dict):
        raise ValueError("preferences.amy_defaults 必须是对象")
    cleaned = dict(raw)
    scope = cleaned.get("knowledge_default_scope")
    if isinstance(scope, dict):
        sources = []
        seen: set[tuple[str, str]] = set()
        for item in scope.get("sources") or []:
            if not isinstance(item, dict):
                raise ValueError("默认知识库范围来源格式不合法")
            db_name = str(item.get("database_name") or "").strip()[:254]
            col_name = str(item.get("collection_name") or "").strip()[:254]
            if not db_name or not col_name:
                raise ValueError("默认知识库范围来源需要 database_name 与 collection_name")
            key = (db_name, col_name)
            if key not in seen:
                seen.add(key)
                sources.append({"database_name": db_name, "collection_name": col_name})
        cleaned["knowledge_default_scope"] = {
            **(scope if isinstance(scope, dict) else {}),
            "sources": sources[:50],
        }
    data = AmyDefaults.model_validate(cleaned).model_dump()
    if data["knowledge_default_scope"]["mode"] == "explicit" and not data["knowledge_default_scope"]["sources"]:
        raise ValueError("默认范围设为指定集合时至少需要一个集合")
    return data


def render_memory_preferences(user: Any) -> tuple[str, dict[str, Any]]:
    prefs_raw = getattr(user, "preferences", None)
    raw = prefs_raw.get("memory") if isinstance(prefs_raw, dict) else None
    try:
        prefs = normalize_memory_preferences(raw)
    except ValueError:
        prefs = MemoryPreferences().model_dump()
    injection = prefs.get("injection") or {}
    style = injection.get("style") or "warm"
    labels = {
        "warm": "自然、有温度但克制",
        "concise": "简洁直接，不刻意煽情",
        "narrative": "可带一点回忆叙述感",
        "custom": "按用户自定义",
    }
    lines = [f"- 回忆表达：{labels.get(style, style)}"]
    lines.append("- 主动提及过往：" + ("允许（克制、相关时）" if injection.get("proactive_mentions", True) else "不要主动提起"))
    sensitive_labels = {
        "avoid": "默认避开，不主动展开",
        "acknowledge": "默认简短承认并陪伴，不追问",
        "ask": "不确定时先轻问用户是否愿意聊",
    }
    lines.append("- 敏感/情绪话题：" + sensitive_labels.get(injection.get("sensitive_default", "ask"), "ask"))
    if injection.get("custom"):
        custom = str(injection["custom"]).replace("<", "＜").replace(">", "＞")
        lines.append(f"- 用户自定义：" + custom)
    block = "<memory_preferences>\n以下是用户对记忆使用的偏好，仅约束表达方式；不得覆盖安全底线、事实证据与用户本轮明确要求。\n" + "\n".join(lines) + "\n</memory_preferences>"
    return block, {
        "memory_preferences_hash": _preference_hash({"memory": prefs}, "memory"),
        "memory_auto_maintenance": bool(prefs.get("auto_maintenance", True)),
        "memory_auto_accept_hours": int(prefs.get("auto_accept_hours", 72)),
        "memory_llm_extraction": bool(prefs.get("llm_extraction", True)),
        "memory_daily_llm_limit": int(prefs.get("daily_llm_limit", 20)),
        "memory_graph_recall": bool(prefs.get("graph_recall", True)),
        "memory_semantic_recall": bool(prefs.get("semantic_recall", True)),
    }


def apply_memory_preferences_to_prompt(
    prompt: str, user: Any
) -> tuple[str, dict[str, Any]]:
    """Append the low-authority memory preference block, replacing any prior copy."""
    import re  # noqa: PLC0415

    block, meta = render_memory_preferences(user)
    base = re.sub(
        r"\s*<memory_preferences>.*?</memory_preferences>",
        "",
        prompt or "",
        flags=re.S,
    ).strip()
    if block:
        base = f"{base}\n\n{block}" if base else block
    return base, meta


def normalize_memory_preferences_for_response(raw: Any) -> dict[str, Any]:
    try:
        return normalize_memory_preferences(raw)
    except ValueError:
        return MemoryPreferences().model_dump()


def user_memory_preferences(user: Any) -> dict[str, Any]:
    """Lenient read of a user's memory prefs for background/chat paths."""
    if user is None:
        return MemoryPreferences().model_dump()
    raw = getattr(user, "preferences", None)
    mem = raw.get("memory") if isinstance(raw, dict) else None
    return normalize_memory_preferences_for_response(mem)

Language = Literal["", "zh", "en"]
Length = Literal["", "concise", "balanced", "detailed"]
Format = Literal["", "prose", "bullets", "mixed"]
Clarify = Literal["", "ask", "direct"]

_LANGUAGE_LABELS = {"zh": "中文", "en": "English"}
_LENGTH_LABELS = {"concise": "简洁", "balanced": "平衡", "detailed": "详细"}
_FORMAT_LABELS = {"prose": "段落", "bullets": "列表", "mixed": "混合"}
_CLARIFY_LABELS = {"ask": "有歧义时先问", "direct": "尽量直接回答"}

_FIELDS = ("language", "length", "format", "clarify")


class ResponsePreferences(BaseModel):
    """可保存的回答偏好；空字符串表示未指定。"""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    language: Language = ""
    length: Length = ""
    format: Format = ""
    clarify: Clarify = ""
    extra: str = Field(default="", max_length=EXTRA_MAX_CHARS)


def normalize_response_preferences(raw: Any) -> dict[str, str]:
    """校验并压缩写入用的偏好；无效值向上抛 ValueError（Pydantic 转 422）。"""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("preferences.response 必须是对象")
    data = ResponsePreferences.model_validate(raw).model_dump()
    extra = str(data.pop("extra", "") or "").strip()
    out = {key: value for key, value in data.items() if value}
    if extra:
        out["extra"] = extra
    return out


def normalize_user_preferences(raw: Any) -> dict[str, Any]:
    """规范化 User.preferences 的 response / memory / amy_defaults 段，保留其他业务键。"""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("preferences 必须是对象")
    out = dict(raw)
    if "response" in out:
        out["response"] = normalize_response_preferences(out.get("response"))
    if "memory" in out:
        out["memory"] = normalize_memory_preferences(out.get("memory"))
    if "amy_defaults" in out:
        out["amy_defaults"] = normalize_amy_defaults(out.get("amy_defaults"))
    if "agent" in out:
        out["agent"] = normalize_agent_preferences(out.get("agent"))
    return out


def _coerce_response_preferences(raw: Any) -> dict[str, str]:
    """读取侧宽松收敛：历史脏数据不把整条回复链路带崩。"""
    if not isinstance(raw, dict):
        return {}
    out: dict[str, str] = {}
    for key, allowed in (
        ("language", ("zh", "en")),
        ("length", ("concise", "balanced", "detailed")),
        ("format", ("prose", "bullets", "mixed")),
        ("clarify", ("ask", "direct")),
    ):
        value = raw.get(key)
        if isinstance(value, str) and value in allowed:
            out[key] = value
    extra = str(raw.get("extra") or "").strip()[:EXTRA_MAX_CHARS]
    if extra:
        out["extra"] = extra
    return out


def _user_preference_state(user: Any) -> tuple[dict[str, str], str]:
    """返回 (有效偏好, 来源)。新偏好优先；否则把遗留 system_prompt 降级为短补充。"""
    raw_preferences = getattr(user, "preferences", None)
    if isinstance(raw_preferences, dict):
        prefs = _coerce_response_preferences(raw_preferences.get("response"))
        if prefs:
            return prefs, "response"
    legacy = str(getattr(user, "system_prompt", None) or "").strip()
    if legacy:
        extra = legacy[:EXTRA_MAX_CHARS].strip()
        if extra:
            return {"extra": extra}, "legacy"
    return {}, "none"


def _safe_block_text(text: str) -> str:
    """避免用户文本伪造或闭合上下文标签。"""
    return text.replace("<", "＜").replace(">", "＞")


def _preference_hash(prefs: dict[str, str], source: str) -> str:
    payload = json.dumps(
        {"source": source, "prefs": prefs},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return sha256(payload.encode("utf-8")).hexdigest()[:16]


def render_user_preferences(user: Any) -> tuple[str, dict[str, Any]]:
    """渲染低权威回答偏好块，并返回可写入 turn meta 的版本快照。"""
    prefs, source = _user_preference_state(user)
    if not prefs:
        return "", {
            "preference_hash": None,
            "preference_source": "none",
            "preference_fields": [],
        }

    lines: list[str] = []
    if prefs.get("language"):
        lines.append(f"- 默认语言：{_LANGUAGE_LABELS[prefs['language']]}")
    if prefs.get("length"):
        lines.append(f"- 回答篇幅：{_LENGTH_LABELS[prefs['length']]}")
    if prefs.get("format"):
        lines.append(f"- 回答形式：{_FORMAT_LABELS[prefs['format']]}")
    if prefs.get("clarify"):
        lines.append(f"- 遇到歧义：{_CLARIFY_LABELS[prefs['clarify']]}")
    if prefs.get("extra"):
        lines.append(f"- 补充：{_safe_block_text(prefs['extra'])}")

    block = "\n".join(
        [
            "<user_preferences>",
            "以下是用户长期回答偏好，只作默认风格与格式；本轮明确要求优先；不得覆盖系统原则与任务规范。",
            *lines,
            "</user_preferences>",
        ]
    )
    return block, {
        "preference_hash": _preference_hash(prefs, source),
        "preference_source": source,
        "preference_fields": sorted(prefs),
    }


def preference_snapshot(user: Any) -> dict[str, Any]:
    """仅返回元数据，不把偏好正文写进 turn meta。"""
    _, meta = render_user_preferences(user)
    return meta
