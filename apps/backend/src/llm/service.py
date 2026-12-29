from asyncio import get_running_loop, sleep
from json import dumps
from typing import AsyncIterator

from fastapi import Depends
from src.client import (
    get_embedding_model,
    get_llm_model,
    get_rerank_model,
    get_tokenizer,
)
from src.config import k, max_model_len, min_relevance_score, p
from src.relation.service import RelationService, get_relation_service
from src.llm.streaming import aiter_sync
from transformers import Qwen2Tokenizer

from .dto.rearank import RerankResult
from .prompt import user_prompt


class LLMService:
    """按角色惰性解析模型句柄。

    纯 LLM 对话只用到 `llm_model`，但旧构造函数要求 embedding / rerank / tokenizer
    在依赖注入阶段就全部就绪：远端模式下只绑了 llm（还没绑 embedding / rerank）时，
    `/api/llm/chat` 会因为「角色 embedding 没有绑定」直接 503；本地模式下分词器不可用
    也会把根本不需要分词器的纯对话拦在门外。这里把三者改成用到才解析（属性访问时
    现取当前绑定），普通对话就只依赖 llm_model 一条。
    """

    def __init__(
        self,
        llm_model,
        embedding_model=None,
        rerank_model=None,
        relation_service: RelationService | None = None,
        tokenizer: Qwen2Tokenizer | None = None,
    ):
        self.llm_model = llm_model
        self._embedding_model = embedding_model
        self._rerank_model = rerank_model
        self.relation_service = relation_service
        self._tokenizer = tokenizer

    @property
    def embedding_model(self):
        if self._embedding_model is None:
            self._embedding_model = get_embedding_model()
        return self._embedding_model

    @property
    def rerank_model(self):
        if self._rerank_model is None:
            self._rerank_model = get_rerank_model()
        return self._rerank_model

    @property
    def tokenizer(self):
        if self._tokenizer is None:
            self._tokenizer = get_tokenizer()
        return self._tokenizer

    async def stream_by_token(self, res):
        # aiter_sync 而不是 `for chunk in res`：res 是**同步**生成器，直接在协程里迭代
        # 会把整个事件循环占住（实测两路并发 1.20 s 而非 0.60 s）。见 streaming.aiter_sync。
        async for chunk in aiter_sync(res):
            choices = chunk.get("choices") or [{}]
            first = choices[0]
            # OpenAI 兼容流里第一个 delta 常常只有 {"role":"assistant"}、工具调用帧整帧没有 content，
            # 原先直接索引 ["delta"]["content"]，碰到这种帧 KeyError 会把整条回答打断。
            # /api/chat 那侧早就是防御式取值（_chunk_content），这里对齐同一套语义。
            content = (first.get("delta") or {}).get("content")
            if content is not None:
                yield dumps(content) + "\n"
            if first.get("finish_reason") == "stop":
                break
            await sleep(0)


    async def stream_by_step(self, iterator: AsyncIterator):
        async for step in iterator:
            if "output" in step:
                event = dumps({"type": "text", "content": step["output"]}) + "\n"
                yield event
            elif "action" in step:
                action = step["action"]
                event = (
                    dumps(
                        {
                            "type": "tool_call",
                            "tool": action.tool,
                            "input": action.tool_input,
                        }
                    )
                    + "\n"
                )
                yield event
            elif "thought" in step:
                event = dumps({"type": "thought", "content": step["thought"]}) + "\n"
                yield event
        yield dumps({"type": "done"}) + "\n"

    def vector_rank(self, context: list[dict]) -> list[dict]:
        """不重排时按向量距离排序，**不截断**。

        距离不能套进 min_relevance_score：那个阈值是给 rerank 的 0..1 相关性分的用的，
        而 MILVUS_METRIC_TYPE=L2，距离越小越好、量纲也不同。
        所以这条路只按距离排，不做阈值过滤 —— 宁可少筛一层，
        也不要把两种分数混在同一个阈值下。

        截断挪到 hydrate_texts 里做：停用或已删除的分块取不到正文，会在补正文时被丢掉。
        先截断再补正文的话，一条停用中的分块就会白占一个 p 名额，
        于是「停用了垃圾内容，结果却少了一条好内容」—— 这正是这个功能最不该有的行为。
        """
        ranked = sorted(context, key=lambda hit: hit.get("distance", float("inf")))
        out = []
        for hit in ranked:
            entity = hit.get("entity") or {}
            out.append(
                {
                    "text": None,
                    "doc_id": entity.get("doc_id"),
                    "chunk_id": entity.get("chunk_id"),
                    "relevance_score": hit.get("distance"),
                    "score_kind": "l2_distance",
                }
            )
        return out

    async def hydrate_texts(
        self, ranked: list[dict], limit: int = p, document_filter=None
    ) -> list[dict]:
        """给向量排序路径补上正文，让 prompt 与引用跟重排路径同构。

        取不到正文的（分块被停用、被删除、或向量是孤儿）先剔掉，再截前 limit 条，
        这样名额留给真正能进 prompt 的内容。
        """
        pairs = [(r["doc_id"], r["chunk_id"]) for r in ranked]
        chunks = await self.relation_service.documentService.chunk_get_many_service(
            pairs, document_filter=document_filter
        )
        by_key = {(str(c.doc_id), c.id): c for c in chunks}
        for r in ranked:
            chunk = by_key.get((str(r["doc_id"]), r["chunk_id"]))
            if chunk is None:
                r["text"] = None
                continue
            r["text"] = chunk.content
            r["section_path"] = getattr(chunk, "section_path", None)
            r["ordinal"] = getattr(chunk, "ordinal", None)
            r["page"] = getattr(chunk, "page", None)
            r["content_hash"] = getattr(chunk, "content_hash", None)
        return [r for r in ranked if r.get("text")][:limit]

    async def rerank(
        self, question: str, context: list[dict], collection_name: str, document_filter=None
    ) -> list[dict]:
        """一次批量重排，替掉「每个向量命中各打一次重排模型」。

        旧写法对 context 里每一条命中各发一次 rerank，而每次只喂一个候选 ——
        给单个文档排序没有意义（它自己就是第一名），
        还把 N 次模型往返 + N 次取正文串在回答路径上。
        现在一次取回全部正文、一次让模型对整批打分，排序交给 unify_filter。
        """
        pairs = [
            (item["entity"]["doc_id"], item["entity"]["chunk_id"])
            for item in context
            if item.get("entity")
        ]
        if not pairs:
            return []
        chunks = await self.relation_service.documentService.chunk_get_many_service(
            pairs, document_filter=document_filter
        )
        if not chunks:
            return []
        document = [
            {
                "text": chunk.content,
                "doc_id": chunk.doc_id,
                "chunk_id": chunk.id,
                "section_path": getattr(chunk, "section_path", None),
                "ordinal": getattr(chunk, "ordinal", None),
                "page": getattr(chunk, "page", None),
                "content_hash": getattr(chunk, "content_hash", None),
            }
            for chunk in chunks
        ]
        part_res = await self.rerank_loop(document=document, question=question)
        return self.unify_filter(data=[part_res], question=question)

    async def rerank_items(self, question: str, items: list[dict]) -> list[dict]:
        """对**已经有正文**的候选整批重排。

        多路召回融合（RRF）之后候选是「跨库的名次序」，正文已经补好了；
        这时要的就是让重排模型重新给一次 0..1 的相关性分，
        并复用 `unify_filter` 的阈值与截断 —— 与单库重排路径同一份语义，
        不开第二套排序规则。
        """
        document = [
            {
                "text": item["text"],
                "doc_id": item["doc_id"],
                "chunk_id": item["chunk_id"],
                "section_path": item.get("section_path"),
                "ordinal": item.get("ordinal"),
                "page": item.get("page"),
                "content_hash": item.get("content_hash"),
            }
            for item in items
            if item.get("text")
        ]
        if not document:
            return []
        part_res = await self.rerank_loop(document=document, question=question)
        return self.unify_filter(data=[part_res], question=question)

    async def rerank_loop(self, document: list[dict], question: str):
        """整批交给重排模型，按**下标**回填元信息。

        旧实现用文本内容做 key 回填。单条时不会撞，一旦批量就是真 bug：
        两个内容相同的分块会在字典里互相覆盖，于是分数正确、doc_id/chunk_id 却张冠李戴，
        引用会指向另一份同名内容。服务端返回的 index 才是可靠键。
        """
        texts = [item["text"] for item in document]

        loop = get_running_loop()
        # k 传整批长度：先让模型把所有候选都排出来，截断交给 unify_filter 的 p，
        # 否则 K=5 会在打分阶段就把第 6 条之后的候选直接丢掉。
        res: RerankResult = await loop.run_in_executor(
            None,
            self.rerank_model.rerank,
            texts,
            question,
            max(k, len(texts)),
            None,
            True,
        )
        for item in res["results"]:
            idx = item.get("index")
            src = document[idx] if isinstance(idx, int) and 0 <= idx < len(document) else None
            if src:
                metadata = {"doc_id": src["doc_id"], "chunk_id": src["chunk_id"]}
                for key in ("section_path", "ordinal", "page", "content_hash"):
                    if src.get(key) is not None:
                        metadata[key] = src.get(key)
                item["metadata"] = metadata
            else:
                item["metadata"] = {}
        return res

    def unify_filter(
        self, data: list[dict], question: str, min_score: float | None = None
    ) -> list[dict]:
        """
        三个修正（都是会静默降低回答质量的）：

        1. 旧实现每个向量命中只留一个 doc 字典，并且在循环里反复覆盖 doc["text"] ——
           命中的是多块时，留下的是**最后一条**，也就是 rerank 降序里的最低分那块。
           这里按 (doc_id, chunk_id) 取最高分。
        2. 旧实现返回的 res 顺序就是向量检索顺序，`res[:p]` 截的是「先检索到的 p 条」，
           重排分数算完了却从没参与过排序。这里按 relevance_score 全局降序后再截 p 条。
        3. 无命中时旧实现返回一个字符串，而本函数签名与所有调用方都按 list[dict] 用：
           create_user_prompt 里 `if context` 对非空字符串为真，于是走
           `[item["text"] for item in context]` —— 遍历的是字符，全部被 "text" in item 过滤掉，
           参考信息变成空串，模型收到「没有参考」却没有任何提示。改为返回 []，
           让 create_user_prompt 的 else 分支给出明确的「无参考信息」文案。
        """
        threshold = min_relevance_score if min_score is None else min_score
        best: dict[tuple, dict] = {}
        for part in data:
            for chunk in part.get("results", []):
                score = chunk.get("relevance_score", 0)
                if score < threshold:
                    continue
                metadata = chunk.get("metadata") or {}
                key = (metadata.get("doc_id"), metadata.get("chunk_id"))
                candidate = {
                    "text": chunk["document"]["text"],
                    "doc_id": metadata.get("doc_id"),
                    "chunk_id": metadata.get("chunk_id"),
                    "relevance_score": score,
                }
                for key in ("section_path", "ordinal", "page", "content_hash"):
                    if metadata.get(key) is not None:
                        candidate[key] = metadata.get(key)
                current = best.get(key)
                if current is None or score > current["relevance_score"]:
                    best[key] = candidate

        ranked = sorted(best.values(), key=lambda item: item["relevance_score"], reverse=True)
        return ranked[:p]

    async def parse_references(self, output: list[dict]):
        if type(output) == str:
            return []
        references = []
        for item in output:
            doc_id = item.get("doc_id")
            document = (
                await self.relation_service.documentService.document_describe_service(
                    document_id=doc_id
                )
            )
            if document:
                document["relevance_score"] = item.get("relevance_score", 0)
                document["chunk_id"] = item.get("chunk_id")
                # 跨库检索时必须告诉客户端这条引用来自哪个库 ——
                # 两个库里同名的文档否则在界面上就是一条东西，链接也跳不对地方。
                if item.get("database_name"):
                    document["database_name"] = item["database_name"]
                    document["collection_name"] = item.get("collection_name")
                references.append(document)
        return references

    def create_user_prompt(self, question: str, context: list[dict]):
        reference = (
            "\n".join([item["text"] for item in context if "text" in item])
            if context
            else "(无参考信息, 请按提示要求返回)"
        )
        return self.truncate_prompt(user_prompt(question=question, reference=reference))

    def truncate_prompt(self, prompt: str) -> str:
        tokens = self.tokenizer.encode(prompt)
        if len(tokens) > max_model_len:
            tokens = tokens[:max_model_len]
            prompt = self.tokenizer.decode(tokens, clean_up_tokenization_spaces=True)
        return prompt


def get_llm_service(
    llm_model=Depends(get_llm_model),
    relation_service=Depends(get_relation_service),
) -> LLMService:
    # 不再把 embedding / rerank / tokenizer 挂进 FastAPI Depends：依赖解析阶段的异常
    # 会绕过路由自己的错误提示（而且纯对话根本不需要它们）。需要时由属性惰性解析。
    return LLMService(llm_model=llm_model, relation_service=relation_service)
