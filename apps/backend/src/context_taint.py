"""上下文信任/污染分类、汇总与传播的共享纯函数。

约定：
- ``trust_level``: ``trusted``（用户/系统直接来源）、``caution``（内部派生/低权威资料）、
  ``untrusted``（外部、文件或已污染来源）。
- ``tainted``: 内容可能带有外部指示或由不可信上下文派生；一旦为 true 一律 fail-closed
  归一化为 ``trust_level=untrusted`` + ``tainted=true``。
- 汇总结果形状：``{"trust_level": ..., "tainted": bool, "sources": {level: count}}``。
"""

from __future__ import annotations

from typing import Any, Iterable

TRUST_LEVELS = ("trusted", "caution", "untrusted")
TRUST_RANK = {"trusted": 0, "caution": 1, "untrusted": 2}

# 显式 ContextRef 类型：外部/文件内容视为不可信且带污染；内部知识/构建内容为低权威 caution。
EXTERNAL_REF_TYPES = frozenset(
    {"url", "attachment", "local_file", "local_dir", "workspace_file"}
)
CAUTION_REF_TYPES = frozenset(
    {
        "kb_database",
        "kb_collection",
        "kb_document",
        "doc",
        "chunk",
        "build_session",
        "build_artifact",
    }
)


def normalize_trust_level(value: Any, *, default: str = "caution") -> str:
    text = str(value or "").strip().lower()
    if not text:
        return default if default in TRUST_LEVELS else "caution"
    if text in TRUST_LEVELS:
        return text
    # 未知/非法标签 fail-closed。
    return "untrusted"


def normalize_pair(
    trust_level: Any, tainted: Any, *, default: str = "caution"
) -> tuple[str, bool]:
    level = normalize_trust_level(trust_level, default=default)
    flagged = bool(tainted) or level == "untrusted"
    if flagged:
        return "untrusted", True
    return level, False


def summarize_taint(
    entries: Iterable[tuple[Any, Any]], *, default: str = "caution"
) -> dict[str, Any]:
    counts = {level: 0 for level in TRUST_LEVELS}
    tainted_any = False
    for level_raw, tainted_raw in entries:
        level, tainted = normalize_pair(level_raw, tainted_raw, default=default)
        counts[level] += 1
        if tainted:
            tainted_any = True
    worst = "trusted"
    for level in TRUST_LEVELS:
        if counts[level]:
            worst = level
    return {"trust_level": worst, "tainted": tainted_any, "sources": counts}


def normalize_summary(summary: Any) -> dict[str, Any]:
    """把外部/历史摘要归一化为统一形状；缺失字段按保守但可组合方式处理。"""
    if not isinstance(summary, dict):
        return summarize_taint([])
    counts = {level: 0 for level in TRUST_LEVELS}
    raw_counts = summary.get("sources")
    if isinstance(raw_counts, dict):
        for level in TRUST_LEVELS:
            try:
                counts[level] = max(0, int(raw_counts.get(level) or 0))
            except (TypeError, ValueError):
                counts[level] = 0
    else:
        level_raw = summary.get("trust_level")
        tainted_raw = summary.get("tainted")
        if level_raw is not None or tainted_raw is not None:
            level, _tainted = normalize_pair(level_raw, tainted_raw, default="caution")
            counts[level] = 1
    tainted_flag = bool(summary.get("tainted")) or counts["untrusted"] > 0
    if tainted_flag and counts["untrusted"] == 0:
        counts["untrusted"] = 1
    worst = "trusted"
    for level in TRUST_LEVELS:
        if counts[level]:
            worst = level
    declared = str(summary.get("trust_level") or "").strip().lower()
    if declared in TRUST_LEVELS and TRUST_RANK[declared] > TRUST_RANK[worst]:
        worst = declared
    if tainted_flag or worst == "untrusted":
        worst = "untrusted"
        tainted_flag = True
    return {
        "trust_level": worst,
        "tainted": bool(tainted_flag),
        "sources": counts,
    }


def merge_taint_summaries(*summaries: Any) -> dict[str, Any]:
    counts = {level: 0 for level in TRUST_LEVELS}
    tainted_any = False
    for raw in summaries:
        if raw is None:
            continue
        norm = normalize_summary(raw)
        for level in TRUST_LEVELS:
            counts[level] += norm["sources"][level]
        if norm["tainted"]:
            tainted_any = True
    worst = "trusted"
    for level in TRUST_LEVELS:
        if counts[level]:
            worst = level
    if tainted_any or worst == "untrusted":
        if counts["untrusted"] == 0:
            counts["untrusted"] = 1
        worst = "untrusted"
        tainted_any = True
    return {
        "trust_level": worst,
        "tainted": tainted_any,
        "sources": counts,
    }


def static_ref_trust(ref_type: Any) -> tuple[str, bool]:
    kind = str(ref_type or "").strip()
    if kind in EXTERNAL_REF_TYPES:
        return "untrusted", True
    # KB/build 与记忆引用默认低权威；记忆引用的实际等级由解析出的 trust/taint 覆盖。
    return "caution", False


def refs_taint(refs: Any) -> dict[str, Any]:
    """按显式 ref 的类型与解析出的 trust/taint 字段汇总上下文污染状态。"""
    entries: list[tuple[Any, Any]] = []
    if isinstance(refs, list):
        for ref in refs:
            if not isinstance(ref, dict):
                continue
            kind = str(ref.get("type") or "").strip()
            static_level, static_tainted = static_ref_trust(kind)
            if static_tainted:
                # 外部/文件类型即使元数据被伪造也保持不可信。
                entries.append((static_level, static_tainted))
            elif "trust_level" in ref or "tainted" in ref:
                entries.append((ref.get("trust_level"), ref.get("tainted")))
            else:
                entries.append((static_level, static_tainted))
    return summarize_taint(entries)


def memory_refs_taint(refs: Any) -> dict[str, Any]:
    """汇总记忆召回 references 的信任/污染；旧记录缺少标签时视为 trusted。"""
    entries: list[tuple[Any, Any]] = []
    if isinstance(refs, list):
        for ref in refs:
            if not isinstance(ref, dict):
                continue
            if "trust_level" in ref or "tainted" in ref:
                entries.append((ref.get("trust_level"), ref.get("tainted")))
            else:
                entries.append(("trusted", False))
    return summarize_taint(entries)


def message_meta_taint(meta: Any) -> dict[str, Any]:
    """从消息 meta 读取本轮上下文污染；兼容旧的 context_refs/attachments 记录。"""
    if not isinstance(meta, dict):
        return summarize_taint([])
    parts: list[dict[str, Any]] = []
    direct = meta.get("context_taint")
    if isinstance(direct, dict):
        parts.append(normalize_summary(direct))
    turn = meta.get("turn")
    if isinstance(turn, dict) and isinstance(turn.get("context_taint"), dict):
        parts.append(normalize_summary(turn["context_taint"]))
    if parts:
        return merge_taint_summaries(*parts)
    entries: list[tuple[Any, Any]] = []
    refs = meta.get("context_refs")
    if isinstance(refs, list):
        for ref in refs:
            if not isinstance(ref, dict):
                continue
            kind = str(ref.get("type") or "").strip()
            static_level, static_tainted = static_ref_trust(kind)
            if (
                not static_tainted
                and ("trust_level" in ref or "tainted" in ref)
            ):
                entries.append((ref.get("trust_level"), ref.get("tainted")))
            else:
                entries.append((static_level, static_tainted))
    attachments = meta.get("attachments")
    if isinstance(attachments, list) and attachments:
        entries.extend([("untrusted", True)] * len(attachments))
    return summarize_taint(entries)

