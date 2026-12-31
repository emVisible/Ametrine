"""ContextAssembler：把 Amy 对话与 Build 项目 brief 的上下文块收成统一 section 契约。

section 只承载已包装好的文本；注入追踪（injection_trace）只记来源 id/版本、
字符数、截断标记与短哈希，不复制正文、个人全文或密钥。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field, replace
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from src.amy.soul import build_amy_system_prompt
from src.context_taint import (
    memory_refs_taint,
    merge_taint_summaries,
    normalize_summary,
    summarize_taint,
)
from src.llm.prompt import wrap_memory_evidence, wrap_reference_material
from src.user.preferences import (
    render_memory_preferences,
    render_user_preferences,
)


def _short_hash(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()[:16]


@dataclass(frozen=True)
class ContextSection:
    name: str
    text: str
    kind: str = "data"
    source: dict[str, Any] = field(default_factory=dict)
    truncated: bool = False
    trust_level: str = "caution"
    tainted: bool = False

    def trace_entry(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "kind": self.kind,
            "source": dict(self.source),
            "chars": len(self.text),
            "truncated": bool(self.truncated),
            "sha256": _short_hash(self.text) if self.text else "",
            "trust_level": self.trust_level,
            "tainted": bool(self.tainted),
        }


def sections_taint(sections: list[ContextSection]) -> dict[str, Any]:
    """按实际注入（非空文本）的 section 汇总上下文信任/污染状态。"""
    entries = [
        (section.trust_level, section.tainted)
        for section in sections
        if section.text
    ]
    return summarize_taint(entries, default="caution")


@dataclass
class ContextBundle:
    system_prompt: str
    prompt_meta: dict[str, Any]
    sections: list[ContextSection]
    meta: dict[str, Any] = field(default_factory=dict)

    def blocks(self) -> list[str]:
        return [section.text for section in self.sections if section.text]

    @property
    def injection_trace(self) -> list[dict[str, Any]]:
        return [section.trace_entry() for section in self.sections if section.text]


def fit_sections(
    sections: list[ContextSection], max_chars: int | None
) -> list[ContextSection]:
    """按顺序保留 section；总预算超限时确定截断后续块并标记 truncated。"""
    if max_chars is None:
        return sections
    budget = max(0, int(max_chars))
    out: list[ContextSection] = []
    used = 0
    for section in sections:
        if not section.text:
            out.append(section)
            continue
        sep = 2 if any(item.text for item in out) else 0
        remaining = budget - used - sep
        if remaining <= 0:
            out.append(replace(section, text="", truncated=True))
            continue
        if len(section.text) > remaining:
            cut = section.text[: max(0, remaining - 1)].rstrip() + "…"
            out.append(replace(section, text=cut, truncated=True))
            used += sep + len(cut)
        else:
            out.append(section)
            used += sep + len(section.text)
    return out


def _safe_project_trace(meta: dict[str, Any]) -> dict[str, Any]:
    projects = meta.get("projects") if isinstance(meta.get("projects"), list) else []
    out = []
    for item in projects:
        if not isinstance(item, dict):
            continue
        out.append(
            {
                "id": item.get("id"),
                "revision": item.get("revision"),
                "checkpoint_ids": list(item.get("checkpoint_ids") or [])[:8],
                "session_ids": list(item.get("session_ids") or [])[:8],
            }
        )
    return {"projects": out}


def _citation_label(citation: dict[str, Any]) -> str:
    title = str(citation.get("title") or "未命名文档")
    parts = [f"《{title}》"]
    version = citation.get("version_label")
    if version:
        parts.append(f"版本 {version}")
    valid_from = citation.get("valid_from")
    if valid_from:
        parts.append(f"生效 {str(valid_from)[:10]}")
    status = citation.get("status")
    if status and status != "active":
        parts.append(f"状态 {status}")
    return " · ".join(parts)


def _reference_blocks(
    citations: list[dict[str, Any]], source_texts: list[str]
) -> str:
    blocks = []
    for idx, citation in enumerate(citations):
        text = (
            source_texts[idx]
            if idx < len(source_texts)
            else citation.get("snippet", "")
        )
        blocks.append(f"[{citation['index']}] {_citation_label(citation)}\n{text}")
    return wrap_reference_material(blocks)


def _personal_memory_trust(personal: dict[str, Any]) -> tuple[str, bool]:
    refs = [ref for ref in (personal.get("references") or []) if isinstance(ref, dict)]
    if refs:
        summary = memory_refs_taint(refs)
        return summary["trust_level"], bool(summary["tainted"])
    if "trust_level" in personal or "tainted" in personal:
        level = str(personal.get("trust_level") or "caution").strip().lower()
        if level not in ("trusted", "caution", "untrusted"):
            level = "untrusted"
        if bool(personal.get("tainted")) or level == "untrusted":
            return "untrusted", True
        return level, False
    return "trusted", False


def build_amy_chat_bundle(
    prepared: Any,
    citations: list[dict[str, Any]],
    source_texts: list[str],
    evidence_status: str,
    evidence_reason: str | None,
    *,
    max_chars: int | None = None,
) -> ContextBundle:
    """构造 Amy chat-only / 兼容路径的 prompt 块，顺序与既有 _build_messages 一致。"""
    has_citations = bool(citations)
    system_prompt, prompt_meta = build_amy_system_prompt(
        prepared.soul,
        has_citations=has_citations,
        evidence_status=evidence_status,
        personal_charter=getattr(prepared, "charter", None),
    )
    preference_block, preference_meta = render_user_preferences(prepared.user)
    memory_pref_block, memory_pref_meta = render_memory_preferences(prepared.user)
    personal = getattr(prepared, "personal", None) or {}
    memory_block = wrap_memory_evidence(personal.get("prompt") or "")

    sections: list[ContextSection] = []

    def add(
        name: str,
        text: str,
        source: dict[str, Any] | None = None,
        *,
        trust_level: str = "trusted",
        tainted: bool = False,
    ) -> None:
        if text:
            sections.append(
                ContextSection(
                    name=name,
                    text=text,
                    kind="data",
                    source=source or {},
                    trust_level=trust_level,
                    tainted=tainted,
                )
            )

    add("preferences", preference_block, {"type": "user_preferences"})
    add(
        "companion_profile",
        getattr(prepared, "companion_profile", "") or "",
        {"companion_id": getattr(prepared, "companion_id", "")},
    )
    add("memory_preferences", memory_pref_block, {"type": "memory_preferences"})
    memory_trust, memory_tainted = _personal_memory_trust(personal)
    add(
        "personal_memory",
        memory_block,
        {
            "type": "personal_memory",
            "event_ids": list(personal.get("event_ids") or []),
            "memory_ids": list(personal.get("memory_ids") or []),
            "version": personal.get("version"),
        },
        trust_level=memory_trust,
        tainted=memory_tainted,
    )
    add(
        "project_state",
        getattr(prepared, "project_context", "") or "",
        {
            "type": "project_state",
            **_safe_project_trace(getattr(prepared, "project_meta", None) or {}),
        },
        trust_level="caution",
    )
    if has_citations:
        ref_text = _reference_blocks(citations, source_texts)
        source_citations = []
        citation_entries: list[tuple[Any, Any]] = []
        for item in citations:
            locator = item.get("locator") if isinstance(item.get("locator"), dict) else {}
            citation_trust = item.get("trust_level")
            citation_tainted = bool(item.get("tainted"))
            if citation_trust in (None, ""):
                citation_trust = "caution"
            citation_entries.append((citation_trust, citation_tainted))
            source_citations.append(
                {
                    "index": item.get("index"),
                    "source_type": item.get("source_type"),
                    "document_id": locator.get("document_id") or item.get("document_id"),
                    "event_id": item.get("event_id"),
                    "version_label": item.get("version_label"),
                    "valid_from": item.get("valid_from"),
                    "status": item.get("status"),
                }
            )
        ref_taint = summarize_taint(citation_entries, default="caution")
        add(
            "kb_references",
            ref_text,
            {"type": "references", "citations": source_citations},
            trust_level=ref_taint["trust_level"],
            tainted=ref_taint["tainted"],
        )

    fitted = fit_sections(sections, max_chars)
    turn_taint = sections_taint(fitted)
    prepared_taint = getattr(prepared, "context_taint", None)
    if isinstance(prepared_taint, dict):
        turn_taint = merge_taint_summaries(turn_taint, normalize_summary(prepared_taint))
    history_taint = getattr(prepared, "history_taint", None)
    if isinstance(history_taint, dict):
        turn_taint = merge_taint_summaries(turn_taint, normalize_summary(history_taint))
    meta_trace = {
        "injection_trace": [section.trace_entry() for section in fitted if section.text],
        "injection_truncated": any(section.truncated for section in fitted),
        "context_taint": turn_taint,
    }
    return ContextBundle(
        system_prompt=system_prompt,
        prompt_meta={
            **prompt_meta,
            **preference_meta,
            **memory_pref_meta,
            **meta_trace,
        },
        sections=fitted,
        meta={},
    )


async def build_project_state_section(
    db: AsyncSession,
    workspace_id: Any,
    *,
    workspace: Any = None,
    max_chars: int | None = None,
) -> ContextSection | None:
    """Build/agent 共用的项目状态 section；只含已确认内容（由 project_context 保证）。"""
    from src.pa import project_context  # noqa: PLC0415

    result = await project_context.build_project_brief(
        db, workspace_id, workspace=workspace, max_chars=max_chars
    )
    text = str(result.get("text") or "")
    if not text:
        return None
    return ContextSection(
        name="project_state",
        text=text,
        kind="data",
        source={
            "type": "project_state",
            "workspace_id": str(workspace_id),
            "revision": result.get("revision"),
            "section_names": sorted((result.get("sections") or {}).keys()),
        },
        truncated=bool(result.get("truncated")),
        trust_level="caution",
    )
