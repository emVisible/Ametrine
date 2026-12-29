"""有尺寸上限的分块器：结构优先，语义只在必要处介入，成本可预测。

为什么不是原来的两条路（实测数字都在交接文档 §15/§16）：

* `SemanticChunker` 直接吃**整篇文档** ⇒ 它对**每一句**都要请求一次向量
  （实测 1,592 字 10.69 s；epub 整本两次 >900 s 都没落库），
  而且它**没有 chunk_size 这个字段** —— 于是 `CHUNK_SIZE=512` 在默认配置下完全不参与，
  实测切出过 1,409 字的块。`.env` 里那两个数是假的。
* `RecursiveCharacterTextSplitter` 便宜但会**从句子中间切开**，对中文/长段落尤其糟。

这里的做法是把两件事分开：
1. **结构优先**：按段落与标题成块，块预算 = `chunk_size - chunk_overlap`，
   相邻块之间带上前一块的尾部句子做 overlap（都在句子边界上，不从句中切）。
   正常排版的文档走这条路**一次 embedding 都不发**。
2. **语义只在超长结构单元内部用**：只有超过 `chunk_size` 的单个段落/标题块才有
   「该从哪儿切」的歧义，这时才对**这一段**跑语义切分；超过 `semantic_max_chars`
   就退回句子对齐的贪心成块并记进日志 —— 那类输入下语义切分要付的是整本的代价，
   而它的收益已经不值得这个价。
3. **硬上限**：任何路径产出的块都过一遍定长切分，保证 ≤ `chunk_size`。

`SEMANTIC_SPLITTER=false` 时走 1+3（不碰 embedding），与旧的定长路径相比仍是进步：
切点落在句子/段落边界上，不再从句中切开。
"""

from __future__ import annotations

import re
from typing import Callable, List, Optional

from langchain.docstore.document import Document

# 断句要认中文标点：默认那套 `(?<=[.?!])\s+` 要求标点后跟空白，
# 中文「。」后面没有空格 ⇒ 整篇文档被当成 1 个句子原样返回（一篇 = 一块 = 一条向量）。
_SENTENCE_SPLIT = re.compile(r"(?<=[.?!。？！;；:：])\s*")
# 结构边界：空行分段，标题行永远和它后面的正文留在同一块里
_PARAGRAPH_SPLIT = re.compile(r"\n\s*\n")
_HEADING = re.compile(r"^(#{1,6}\s|\d+[.、]\s|[一二三四五六七八九十]+[、.])")
_MIN_PIECE = 40


def split_sentences(text: str) -> list[str]:
    parts = [p for p in _SENTENCE_SPLIT.split(text) if p and p.strip()]
    if not parts:
        return [text] if text.strip() else []
    # 过碎的片段（比如一连串短句）并进前一句，避免 overlap 里塞满标点
    merged: list[str] = []
    for p in parts:
        if merged and len(p) < _MIN_PIECE and len(merged[-1]) + len(p) < _MIN_PIECE * 6:
            merged[-1] = f"{merged[-1]} {p}".strip()
        else:
            merged.append(p.strip())
    return merged


def _heading_info(line: str) -> tuple[int, str] | None:
    """识别标题行并返回 (层级, 标题文本)。"""
    markdown = re.match(r"^(#{1,6})\s+(.*)$", line.strip())
    if markdown:
        return len(markdown.group(1)), markdown.group(2).strip()[:200]
    numbered = re.match(r"^(\d+[.、])\s*(.*)$", line.strip())
    if numbered:
        return 1, line.strip()[:200]
    chinese = re.match(r"^([一二三四五六七八九十]+[、.])\s*(.*)$", line.strip())
    if chinese:
        return 1, line.strip()[:200]
    return None


def structural_units_with_paths(text: str) -> list[tuple[str, str]]:
    """段落级结构单元 + 标题路径；标题行粘到紧随其后的段落上。"""
    raw = [b.strip() for b in _PARAGRAPH_SPLIT.split(text) if b.strip()]
    units: list[tuple[str, str]] = []
    stack: list[tuple[int, str]] = []
    pending_heading = ""

    def _push_heading(level: int, title: str) -> None:
        while stack and stack[-1][0] >= level:
            stack.pop()
        stack.append((level, title))

    def _path() -> str:
        return " > ".join(title for _, title in stack)[:512]

    for block in raw:
        lines = block.splitlines()
        if len(lines) > 1:
            info = _heading_info(lines[0])
            if info is not None:
                level, title = info
                _push_heading(level, title)
                rest = "\n".join(lines[1:]).strip()
                if rest:
                    units.append((f"{lines[0]}\n{rest}", _path()))
                else:
                    pending_heading = lines[0]
                continue
        info = _heading_info(block)
        if info is not None and len(lines) == 1:
            level, title = info
            _push_heading(level, title)
            pending_heading = block
            continue
        content = f"{pending_heading}\n{block}" if pending_heading else block
        pending_heading = ""
        units.append((content, _path()))
    if pending_heading:
        units.append((pending_heading, _path()))
    return units


def structural_units(text: str) -> list[str]:
    """段落级结构单元（保持旧接口）；标题行粘到紧随其后的段落上，不单独成块。"""
    return [unit for unit, _path in structural_units_with_paths(text)]


class BoundedChunker:
    """`chunk_size` 在这里是**承诺**，不是建议。"""

    def __init__(
        self,
        *,
        chunk_size: int,
        chunk_overlap: int = 0,
        semantic: bool = False,
        semantic_max_chars: int = 20000,
        semantic_factory: Optional[Callable[[], object]] = None,
        on_skip: Optional[Callable[[str], None]] = None,
    ):
        self.chunk_size = max(120, int(chunk_size))
        # overlap 只吃预算的一小部分：块太小的时候留 1/4 给重叠会把正文挤没
        self.chunk_overlap = max(0, min(int(chunk_overlap), self.chunk_size // 3))
        self.semantic = semantic
        self.semantic_max_chars = semantic_max_chars
        self._semantic_factory = semantic_factory
        self._on_skip = on_skip
        self._semantic_splitter = None

    # ── 对外形状与 langchain 的分块器一致（loader.py 只调这两个方法）──
    def split_documents(self, documents: List[Document]) -> List[Document]:
        out: List[Document] = []
        for doc in documents:
            chunks = self.split_text_with_meta(doc.page_content)
            for ordinal, (piece, section_path) in enumerate(chunks):
                metadata = dict(doc.metadata or {})
                if section_path:
                    metadata["section_path"] = section_path
                metadata["ordinal"] = ordinal
                if "page" in metadata and metadata["page"] is not None:
                    try:
                        metadata["page"] = int(metadata["page"])
                    except (TypeError, ValueError):
                        pass
                out.append(Document(page_content=piece, metadata=metadata))
        return out

    def split_text(self, text: str) -> List[str]:
        return [piece for piece, _path in self.split_text_with_meta(text)]

    def split_text_with_meta(self, text: str) -> list[tuple[str, str]]:
        budget = self.chunk_size - self.chunk_overlap
        units = structural_units_with_paths(text)
        if not units:  # 没有段落结构的长文：整篇就是一个单元
            units = [(text.strip(), "")] if text.strip() else []

        chunks: list[tuple[str, str]] = []
        buf = ""
        buf_path = ""
        for unit, path in units:
            if len(unit) > self.chunk_size:
                if buf:
                    chunks.append((buf, buf_path))
                    buf, buf_path = "", ""
                for piece in self._split_oversized(unit, budget):
                    chunks.append((piece, path))
                continue
            if buf and (len(buf) + len(unit) + 2 > budget or path != buf_path):
                chunks.append((buf, buf_path))
                buf, buf_path = "", ""
            if buf:
                buf = f"{buf}\n\n{unit}".strip()
            else:
                buf = unit
                buf_path = path
        if buf:
            chunks.append((buf, buf_path))

        return self._apply_overlap([(c, p) for c, p in chunks if c.strip()])

    def _split_oversized(self, unit: str, budget: int) -> list[str]:
        if self.semantic and len(unit) <= self.semantic_max_chars:
            semantic = self._semantic_pieces(unit)
            if semantic:
                return self._enforce([s for s in semantic if s.strip()], budget)
            # 语义切分没结果（embedding 上游坏了、或构造不出来）⇒ 退回句子对齐，
            # 而不是把整次入库带崩 —— 降级已经在 _semantic_pieces 里记过了。
        elif self.semantic:
            self._note_skip(
                f"有一个 {len(unit)} 字的结构单元超过了语义切分上限 "
                f"{self.semantic_max_chars}，本块退回句子对齐切分"
            )
        return self._pack_sentences(unit, budget)

    def _semantic_pieces(self, unit: str) -> list[str]:
        try:
            splitter = self._get_semantic_splitter()
            if splitter is None:
                return []
            return [p for p in splitter.split_text(unit) if p and p.strip()]  # type: ignore[attr-defined]
        except Exception as exc:  # noqa: BLE001 —— 语义是加分项，不该决定入库成不成
            # 包括「embedding 句柄根本构造不出来」：那条以前会在第一步就把整次上传带崩，
            # 而那篇文档本来用句子对齐就能进库。
            self._note_skip(
                f"语义切分不可用（{type(exc).__name__}），该单元退回句子对齐切分"
            )
            return []

    def _get_semantic_splitter(self):
        if not self.semantic or self._semantic_factory is None:
            return None
        if self._semantic_splitter is None:
            self._semantic_splitter = self._semantic_factory()
        return self._semantic_splitter

    def _pack_sentences(self, unit: str, budget: int) -> list[str]:
        """句子对齐的贪心成块：宁可短一点，也不从句子中间切。"""
        out: list[str] = []
        buf = ""
        for sentence in split_sentences(unit):
            if len(sentence) > self.chunk_size:
                if buf:
                    out.append(buf)
                    buf = ""
                # 连一句都超上限（无标点的长串、代码块）：只剩定长这一条路
                out.extend(self._hard_cut(sentence))
                continue
            if buf and len(buf) + len(sentence) + 1 > budget:
                out.append(buf)
                buf = sentence
            else:
                buf = f"{buf} {sentence}".strip() if buf else sentence
        if buf:
            out.append(buf)
        return out

    def _enforce(self, pieces: list[str], budget: int) -> list[str]:
        """最后一道闸：任何来源的块都不许超过 chunk_size。"""
        out: list[str] = []
        for piece in pieces:
            if len(piece) <= self.chunk_size:
                out.append(piece)
            else:
                out.extend(self._hard_cut(piece))
        return out

    def _hard_cut(self, piece: str) -> list[str]:
        """定长切分，并且**长度真的等于上限**。

        不能直接把 `RecursiveCharacterTextSplitter` 的输出当作最终答案：它带
        `keep_separator=True`，被留下的标点会加在片段上 —— 实测于是切出 513 字的块，
        而 `CHUNK_SIZE=512`。既然这一节的承诺是「上限」，超一个字符也算没做到。
        """
        out: list[str] = []
        rest = piece
        while len(rest) > self.chunk_size:
            # 在预算内尽量退到最近的空白/句末，退不动才硬切
            window = rest[: self.chunk_size]
            cut = max(window.rfind(" "), window.rfind("\n"), window.rfind("。"), window.rfind("."))
            if cut <= 0:
                cut = self.chunk_size
            out.append(rest[:cut].strip() or rest[:cut])
            rest = rest[cut:].lstrip()
        if rest:
            out.append(rest)
        return out

    def _apply_overlap(self, chunks: list[tuple[str, str]]) -> list[tuple[str, str]]:
        if self.chunk_overlap <= 0 or len(chunks) < 2:
            return chunks
        out = [chunks[0]]
        for (prev, prev_path), (cur, cur_path) in zip(chunks, chunks[1:]):
            tail = _tail_at_sentence(prev, self.chunk_overlap)
            if tail and not cur.startswith(tail) and len(tail) + 1 + len(cur) <= self.chunk_size:
                out.append((f"{tail}\n{cur}", cur_path or prev_path))
            else:
                out.append((cur, cur_path))
        return out

    def _note_skip(self, reason: str) -> None:
        if self._on_skip:
            self._on_skip(reason)


def _tail_at_sentence(text: str, limit: int) -> str:
    """取 text 末尾 limit 以内的尾巴，作为下一块的前缀。

    必须返回 text 的**真实后缀**：前一版是拿 `split_sentences` 的产物截尾，
    而那个函数为了合并短句会在片段之间补空格 —— 于是「overlap」是一段重新拼装出来的文本，
    不是上一块的内容。中文原文里没有那些空格，等于分块器往下一块里塞了并不存在的字。
    现在只在原始文本上操作：先按预算取尾，再把左端推到最近的句子边界。
    """
    if limit <= 0 or not text:
        return ""
    tail = text[-limit:]
    starts = [i + 1 for i, ch in enumerate(tail) if ch in "。？！；?!;：:" and i + 1 < len(tail)]
    # 取最靠前的那个句末之后：宁可少重叠一点，也不要从句中开始。
    # 注意这里是切片 `[n:]` 而不是取值 `[n]` —— 少一个冒号就等于「overlap 只有一个字」，
    # 而它照样能通过「b 以 tail 开头」那种弱断言。
    return tail[min(starts):] if starts else tail
