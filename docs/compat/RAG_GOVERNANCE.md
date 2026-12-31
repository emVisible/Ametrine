# RAG 知识治理与可信检索

本文件记录蓝图 `docs/plans/2026-12-29-rag-knowledge-governance-blueprint.md` 落地后的运行口径、接口、迁移回滚与评测方法。目标是「先治理，后智能」：PG 为唯一事实源，Milvus 只是可重建的向量派生层。

## 1. 文档生命周期与默认过滤

- 状态：`draft` / `active` / `superseded` / `archived`；旧数据迁移后默认 `active`，无版本、无有效期。
- 治理字段：`doc_group_id`、`version_label`、`status`、`valid_from`、`valid_to`、`source_url`、`language`、`domain`、`tags`、`normalized_hash`、`superseded_by`、`supersedes_id`。
- 分块结构字段：`section_path`、`ordinal`、`page`、`content_hash`。
- 同集合同 `doc_group_id` 激活新版本时，旧的 `active` 成员自动变为 `superseded` 并写入 `valid_to`；旧版本保留可查，可再次激活回滚。
- **默认检索只返回 `active` 且处于有效期内的文档**（`DocumentFilter()`）。显式历史查询用 `status=superseded` 或 `status=all` / `as_of`（命中测试与 API 参数均可表达），引用与上下文会带 `version_label/status/valid_from`。
- **同组唯一 active**：数据库 partial unique index `uq_document_active_group (collection_id, doc_group_id) WHERE status='active' AND doc_group_id IS NOT NULL` 兜底；元数据把状态改为 `active` 也必须经 `DocumentService` 的版本激活（先让旧版 `superseded` 落库，再激活新版），旧文档 `doc_group_id IS NULL` 不参与该约束。
- 统一过滤覆盖：向量召回（PG 计算可检索 doc_id 下推 Milvus filter；v2 集合同样写有 `doc_status/valid_from/valid_to/domain/language` 标量）、PG 词法召回、PG 正文补全（`chunk_get_many_service`）、Amy、命中测试、Build `kb_search`、ContextResolver。
- 词法检索口径：当前保留 PG trigram 索引上的 ILIKE 词项召回（英文/标识符完整词 + 中文二元组）+ RRF 融合；候选方案 PG FTS `simple` 在本部署没有中文分词/子串能力，不优于当前实现，未切换。词法异常会回退向量路径并在 trace/管理台标记 `degraded=lexical_unavailable`，不静默失败。

## 2. 版本与元数据 API

- `PATCH /api/relation/document/{id}/metadata`：更新领域、语言、版本、状态、有效期、来源、标签。
- `POST /api/relation/document/{id}/activate`：激活指定版本并使同组其他 `active` 版本失效（审计 `kb-version`）。
- `GET /api/relation/document/{id}/versions`：列出同组版本（受 ACL 过滤）。
- `POST /api/relation/document/backfill-hashes`：管理员回填旧文档/旧分块的去重哈希（幂等）。

## 3. 去重与审阅

- 同一集合内：先按文件 `sha256`，再按归一化正文哈希（NFKC/小写/空白归一）检查；完全重复默认 409 拒绝并清理暂存文件。
- 若显式指定同 `doc_group_id` 且给出新的 `version_label`，允许作为新版本入库；激活后旧版自动 `superseded`。同组同版本标签重复会被拒绝，需走审阅或换标签。
- 跨集合命中相同内容只提示（记录在文档 `meta.dedupe.cross_collection_matches`），不误拒。
- 分块级：按 `content_hash` 精确去重，重复块不写入索引（`meta.dedupe.chunks_skipped_duplicate` 记录数量）；同版本组新版本不与自己旧版互相去重。
- 近似重复：按归一化正文相似度 + 分块重合率打分，达到阈值（默认 0.82）只生成 `kb_review_candidate` 待审阅候选，不自动删除或覆盖。
- 审阅 API：
  - `GET /api/relation/document/reviews?collection_id=&status=&kind=`
  - `POST /api/relation/document/reviews/{id}/resolve`，`action` 为 `ignore`（忽略）、`merge`（归档候选文档并标记合并目标）、`supersede`（候选替代匹配文档并成为 active）；动作幂等、写 `kb-review` 审计，不物理删除文档。

## 4. 异步入库任务

- 任务表 `kb_ingest_job` 复用 `src/jobs/queue.py` 的领取/退避重试/过期恢复原语，由 `WorkerRegistry` 中的 `kb_ingest` worker 消费；单 worker 部署下与其它 worker 一起启动/停止。
- 任务类型：`upload`（暂存原文 → 共享入库核心，含去重/清理）、`reindex`（复用文档重建逻辑）、`import`（Build 产物导入知识库）、`rebuild_collection`（集合 schema v2 重建）。失败按 `max_attempts` 退避重试，非重试错误（4xx/409/415/422/501）立即失败；最终失败或取消清理上传原文暂存文件。
- 接口：
  - `POST /api/relation/document/upload-jobs`（单文件异步）
  - `POST /api/relation/document/batch-upload`（多文件，逐文件返回 job 或错误，单文件失败不影响其他文件）
  - `POST /api/relation/document/{id}/reindex-jobs`
  - `POST /api/build/sessions/{session_id}/artifacts/{artifact_id}/import-kb-jobs`（confirm=true）
  - `GET /api/relation/document/jobs` / `GET .../jobs/{id}` / `POST .../jobs/{id}/cancel` / `POST .../jobs/{id}/retry`
  - 兼容入口：`POST /upload`、`POST /{id}/reindex` 与 Build `import-kb` 保持同步响应不变。
- 失败清理：共享入库核心在 PG/向量写入失败时删除本次新建的 chunk/document、尽力删除对应向量并清理暂存原文，不留下半条记录。

## 5. 解析能力矩阵

- `GET /api/relation/document/parsers` 返回当前部署逐扩展名的真实解析能力（`supported/available/unavailable/parsers`，含缺失依赖与处理建议）；`scripts/doctor.py` 继续做部署体检。
- 代码白名单只接受解析器实际认识的后缀；当前本机安装环境实测：可用 `.csv .docx .eml .html .markdown .md .odt .epub .pdf .pptx .txt .xlsx`；仍缺依赖的是 `.doc .ppt`（需要 LibreOffice/soffice 先转成 OOXML，补齐后接口自动变为可用）。
- `.pdf` 走 `loader.py` 的 `_PdfTextLoader`（pypdf 逐页提取，保留 `page` 元数据；扫描件/加密 PDF 明确报 501 缺 OCR/需去密码，不静默返回空）；`.odt` / `.epub` 走纯 Python zip+XML/HTML 解析（不依赖 pandoc/ebooklib；EPUB 按 OPF spine 顺序，忽略 script/style），均不启用重型 unstructured PDF 栈，避免与推理环境的 torch 版本冲突。
- 解析限制：轻量解析只提文本，不做 PDF OCR/版面还原、ODT 样式/批注、EPUB 排版；需要 OCR 或复杂版式的 PDF 请先转文字版。
- 不支持/缺依赖时返回 415/501 且不落盘、不写 PG；可再用 `GET /api/relation/document/parsers` 或 `doctor.py` 查缺什么。

## 6. Milvus schema v2 与回滚

- 新建集合写入 schema v2 标量字段：`doc_group_id/doc_status/valid_from/valid_to/domain/language`；旧集合仍可查询（读取兼容），检索统一以 PG 可检索 doc_id 下推过滤兜底，因此旧集合的 active 语义不被破坏。
- 从 PG 分块重建某集合（需确认）：
  ```bash
  apps/backend/.venv/bin/python scripts/rebuild_kb_collection.py \
    --database <db> --collection <collection> --confirm
  ```
- 回滚：重建脚本先 drop 再按 v2 创建，操作前请先做备份（见 `OPERATIONS.md` §3）；旧代码回退时新增标量字段不影响旧代码检索，如需完全回到旧 schema 可对目标集合重新用旧版本代码创建并重导入（PG 原文与分块始终是事实源）。Milvus PG 双侧不一致时可先跑数据库备份校验；不要直接编辑 Milvus 向量。

## 7. 管理台、Trace 与质量队列

- `AdminVector` 集合页：元数据/版本编辑与版本链激活、版本状态徽章、重复/冲突审阅、入库任务列表（状态/重试/取消）、统一命中测试（状态/领域/语言/deep/rerank 开关，展示过滤→向量/词法候选→重排/返回阶段与降级原因）。
- `AdminQueue` 未解决/差评队列：把 Amy 的 `retrieval_trace_summary` 归一成统一检索事实（过滤条件、候选/返回、rerank/degraded、引用版本、查询语句），与旧 `retrieval` 遥测同构；不编造缺失字段。
- 引用卡片（Amy 对话）展示版本文档的 `version_label/status/valid_from/section_path/page`（旧数据缺失时不显示，不伪造）。
- **前后端构建指纹**：`/health` 与 `/api/system/build` 返回后端进程启动时冻结的 `build.fingerprint`（git 短 SHA + 后端源码最大 mtime 秒 + 文件数）；前端在开发模式向 Vite 的 `/__ametrine_build` 取当前期望指纹、生产构建期注入 `VITE_BACKEND_BUILD`，不一致时在应用顶部提示重启后端，避免「前端热更、旧后端进程还在跑」静默 404。

## 8. Golden 评测与基线

- 固定数据集：`apps/backend/tests/fixtures/rag_golden.jsonl`（8 条，覆盖 game 事实、综合、不可答、旧版本、重复、冲突）；配套语料 `rag_golden_corpus.json`（6 篇：代理指南 v2.1、计费旧版 v1.0 + 生效版 2026-11、治理基线 v1.0、归档副本、草稿冲突）。
- 在线评测：
  - 针对已存在语料的集合：
    ```bash
    apps/backend/.venv/bin/python scripts/rag_eval.py \
      --database game --collection test \
      --json-out /tmp/rag-eval.json
    ```
  - 自包含可复现基线（创建临时隔离集合 → 导入固定 golden 语料 → 评测 → 清理集合/文档/向量/原文）：
    ```bash
    apps/backend/.venv/bin/python scripts/rag_eval.py --seed --database game \
      --json-out docs/compat/rag_eval_baseline.json
    ```
  指标定义：`hit_at_k` 与 `mrr` 按期望文档标题+版本匹配；`citation_accuracy` 为每个可答问题返回了匹配期望的引用（不可答问题无引用记为正确）；`unsupported_answer_rate` 为不可答问题仍返回引用的比例；`old_version_error_rate` 为出现禁止版本/非 active 状态/禁止标题的比例；同时输出平均与 p95 延迟。超过阈值以非零退出。
- 离线自检（不连库，验证指标/门禁逻辑）：`apps/backend/.venv/bin/python scripts/rag_eval.py --self-test`（当前仓库最小基线：8 条、hit@k=0.875、MRR=0.875、citation_accuracy=1.0、unsupported=0、old_version_error=0；这是理想检索自检基线，不等于线上语料质量基线）。
- 线上真实基线（2026-12-29 本机 live，PG + Milvus + 远端 embedding qwen3-embedding-8b；rerank 未绑定）：
  - 报告：`docs/compat/rag_eval_baseline.json`（`--seed` 临时集合已清理）。
  - 指标：8 条，`hit_at_k=0.875`、`mrr=0.875`、`citation_accuracy=0.875`、`unsupported_answer_rate=0.125`、`old_version_error_rate=0.0`、`avg_latency_ms≈4073`、`p95≈5598`（远端 embedding 网络波动下约 4.1s / 5.6–6.6s），阈值门通过。
  - 解读：唯一未命中的是明显不可答问题（火星办公室租金）；在 rerank 未绑定、降级为向量/RRF 直出时没有相关性阈值，因此不可答问题仍会带回 3 条 active 文档（unsupported=0.125）。这是环境缺 rerank 绑定的真实损失，不能当作已解决；绑定可用 rerank 后应复跑同一 `--seed` 命令对比该指标。旧版本（计费 v1.0）、归档副本、草稿冲突在默认 active 查询中均未出现（old_version_error=0）。
- 2026-12-29 本机 live 冒烟（临时后端 3199 连接真实 PG/Milvus/远端 embedding，game/test 17 篇文档）：
  - `/api/relation/document/parsers` 返回可用/不可用矩阵；统一命中测试走 `RetrievalService`，rerank 未绑定时返回 `mode=vector`、`degraded=rerank_unavailable`（显式降级，不冒充重排）；
  - 异步上传 v1/v2 任务由 `kb_ingest` worker 完成；v2 激活后 v1 变 `superseded` 且 `supersedes_id/superseded_by` 成对；默认 active 检索不再返回 v1，显式 `status=superseded` 历史查询返回 v1 并带版本/状态；近似重复生成 `version_conflict` 待审阅候选；
  - 冒烟文档、向量、原文、任务与审阅候选已清理，live 文档数恢复 17。

## 9. 备份与恢复

备份已包含 `document` 引用的 `DOC_ADDR` 原文文件与逐文件 sha256，恢复验证会把原文校验并复制到临时目录；步骤见 `docs/compat/OPERATIONS.md` §3/§4。
