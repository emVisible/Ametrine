"""Isla 统一入口的纯规则层：意图分类、引用使用判定、是否需要检索。

这里不调用模型，也不碰数据库：规则可单测、可复现，误判由可见的覆盖按钮纠正。
"""

from __future__ import annotations

import re

ISLA_INTENTS = ("answer", "research", "task", "memory")

_MEMORY_RE = re.compile(
    r"^\s*(?:请\s*)?(?:(?:你|您)\s*)?(?:帮我\s*)?(?:记住|记一下|记下|remember(?:\s+that)?)",
    re.IGNORECASE,
)

_TASK_PATTERNS = [
    # 明确的请求式：帮我做/修改/生成……（“查一下”不在动词表里，不能把查资料变派任务）
    re.compile(
        r"^\s*(?:请|麻烦)?\s*(?:你|您)?\s*(?:帮我|替我|给我|帮忙|为我)\s*"
        r"(?:把|将)?\s*(?:做|改|修改|修复|实现|生成|创建|写|编写|撰写|整理成?|制作|"
        r"运行|执行|检查|部署|提交|转换|导出|构建|开发|搭建|设计|重构|画|删|去掉|加上|更新|合并|拆)",
        re.IGNORECASE,
    ),
    # 把 X 做/改成/整理成……
    re.compile(
        r"^\s*(?:请|麻烦)?\s*把.{1,120}?"
        r"(?:改|做|写|生成|整理|制作|修|实现|创建|导出|转换|删|去掉|加上|更新|重构|合并|拆)",
        re.IGNORECASE,
    ),
    # 直接以执行动词开头（写/生成/修改……）
    re.compile(
        r"^\s*(?:请|麻烦)?\s*(?:生成|修改|修复|实现|创建|编写|撰写|整理成|制作|运行|执行|"
        r"部署|提交|转换|导出|构建|开发|搭建|重构|设计|做|改|写)(?:一|个|份|下|这|那|吧|\s|$)",
        re.IGNORECASE,
    ),
    # 英文执行动词
    re.compile(
        r"^\s*(?:please\s+)?(?:help\s+me\s+)?"
        r"(?:make|build|create|write|generate|edit|modify|fix|implement|refactor|run|"
        r"execute|check|deploy|commit|convert|export|draft)\b",
        re.IGNORECASE,
    ),
]

_RESEARCH_RE = re.compile(
    r"(调研|研究|综述|对比|比较|竞品|深度分析|多源|文献综述|investigate|research|compare|comparison|"
    r"survey|deep\s+dive|literature\s+review)",
    re.IGNORECASE,
)

_CASUAL_RE = re.compile(
    r"^\s*(?:hi|hello|hey|你好|您好|嗨|哈喽|谢谢|多谢|thanks|thank\s+you|在吗|早上好|上午好|下午好|晚上好)"
    r"(?:[\s,，.。!！~～]*(?:呀|啊|哦|呢|吗)?)*[\s,，.。!！~～]*$",
    re.IGNORECASE,
)

_PURE_TEXT_TRANSFORM_RE = re.compile(
    r"^\s*(?:请|麻烦)?\s*(?:帮我)?\s*(?:翻译|润色|改写|重述|换个说法|总结这段|概括这段|解释一下这句|"
    r"translate|rewrite|paraphrase|polish)",
    re.IGNORECASE,
)

_KB_HINT_RE = re.compile(
    r"(知识库|资料|文档|库里|笔记|记录|之前|上次|我记得|history|knowledge\s*base|document|notes?)",
    re.IGNORECASE,
)


def classify_intent(message: str, override: str | None = None) -> tuple[str, str]:
    """返回 ``(intent, source)``；source 为 ``override`` 或 ``auto``。"""
    if override in ISLA_INTENTS:
        return override, "override"
    text = (message or "").strip()
    if not text:
        return "answer", "auto"
    if _MEMORY_RE.match(text):
        return "memory", "auto"
    if any(pattern.search(text) for pattern in _TASK_PATTERNS):
        return "task", "auto"
    if _RESEARCH_RE.search(text):
        return "research", "auto"
    return "answer", "auto"


def strip_memory_prefix(text: str) -> str:
    """记忆提案保留用户原意，只去掉开头的“记住/记一下”指令词。"""
    cleaned = _MEMORY_RE.sub("", (text or "").strip(), count=1).strip()
    return cleaned or (text or "").strip()


def should_retrieve_kb(message: str, intent: str, has_kb: bool) -> bool:
    """M1 的保守检索触发：问候和纯文字加工不查 KB；其余带 KB 的问答先查一次。"""
    if not has_kb or intent not in ("answer", "research"):
        return False
    text = (message or "").strip()
    if not text or _CASUAL_RE.match(text):
        return False
    if _PURE_TEXT_TRANSFORM_RE.match(text) and not _KB_HINT_RE.search(text):
        return False
    return True


_CITATION_MARK_RE = re.compile(r"\[(\d{1,3})\]")


_PERSONAL_MEMORY_QUERY_RE = re.compile(
    r"(我之前|上次|以前我|我说过|我提过|我记得|我的偏好|我的习惯|我跟你提过|"
    r"remember\s+what\s+i|did\s+i\s+tell\s+you|my\s+preference)",
    re.IGNORECASE,
)


def asks_personal_memory(message: str) -> bool:
    return bool(_PERSONAL_MEMORY_QUERY_RE.search(message or ""))


def detect_citation_usage(answer_text: str, citations: list[dict]) -> tuple[list[dict], bool]:
    """把题面 [n] 标记回填到 citation.usage；不改写没有标记的来源。"""
    used = {int(match) for match in _CITATION_MARK_RE.findall(answer_text or "")}
    any_cited = False
    for citation in citations:
        try:
            index = int(citation.get("index"))
        except (TypeError, ValueError):
            continue
        if index in used and citation.get("available", True):
            citation["usage"] = "cited"
            any_cited = True
        elif citation.get("available", True):
            citation["usage"] = "retrieved"
    return citations, any_cited
