# PA 数据边界、事实源与兼容清单

- 日期：2026-12-28（最近修订：2026-12-30，PAOS Wave 6 项目理解簇）
- 适用基线：`8a53a71` 起、`docs/plans/2026-12-28-pa-amy-dsh-refactor-blueprint.md`（M4）之后。

## 1. 事实源矩阵

| 数据 | 权威源 | 投影/派生 | 写入入口 | 边界 |
| --- | --- | --- | --- | --- |
| 项目状态 / 项目时间线 / checkpoint | `pa_project_log`（append-only） | `pa_project_state`（可重建归约） | `src/pa/project_state.append_project_log()`（唯一写入口，支持 `dedupe_key` 幂等） | 项目知识只在确认区注入；候选需用户确认 |
| 项目理解簇（项目 claim / 候选） | `pa_project_log`（append-only：`understanding` / `understanding_confirm` / `understanding_reject` / `understanding_supersede` / `understanding_retract` / `understanding_verify`；payload 含 `claim_id/kind/text/scope/evidence/depends_on/verification/origin/model_meta`） | `pa_project_understanding`（`PaProjectUnderstanding` 可重建投影；文件依赖 SHA-256 校验派生 `stale` 标记，不回写日志） | `UnderstandingService`（`src/pa/understanding_service.py`）复用 `append_project_log`；LLM 蒸馏 `understanding_distill` 仅写 candidate（`dedupe_key` 幂等，受 opt-in 预算/严格校验约束） | 仅 active+fresh 进入 brief/runtime/共享快照；候选与 stale 仅可写成员显式请求可见并带原因；证据仅接受项目内相对路径+SHA-256 或同 workspace log/ref（拒绝绝对/越界/符号链接/缺失），claim 文本/scope/ref/note 拒绝凭据与本地绝对路径并脱敏；写入/重建/蒸馏在锁住工作区行的同一事务内追加日志+重建投影+刷新 stale+审计，蒸馏去重覆盖 retracted/superseded 且候选数只计实际新增；不复制个人记忆、不存完整会话/绝对路径；变更审计 `profile=pa-understanding` |
| 任务时间线（兼容 API） | `pa_task_event` | 任务详情/时间线 API | `src/pa/events.append_task_event()`（`PaTaskService._append_event` 委托） | 仅任务时间线，不参与项目状态重建 |
| 任务 / 工作项 | `pa_task` | `PaTaskService._serialize_task` | `src/pa/work_items.py` / `dispatch.py`（facade `PaTaskService`） | 活跃任务同一会话最多一个；终态不自动变 ready |
| 审批 / 提问注意力 | `pa_attention` | 统一收件箱 / 移动端 Inbox | `src/pa/attention.py` 单入口；BuildInteraction `reply_to` 幂等 | `user_id` 归属校验；隐藏 Amy 会话审批可进收件箱 |
| 通知 outbox | `pa_notification` | 移动端 push loop | `pa/attention.py`（`_ensure_notification` / `_withdraw_notification`） | 与注意力状态同步撤回 |
| 项目会话投影 | `build_session` / `build_run` / `build_event` | `PaProjectService` viewer-scoped 投影（Web/Mobile/Amy 共用） | `src/pa/project_service.py` | 会话、主会话、任务、注意力、checkpoint 引用按 viewer 过滤并排除隐藏 surface |
| 执行事件 / 流式 token | dsh 会话日志 + `build_event`；live 仅瞬时体验 | Amy `Message`（对话/审计） | `EngineSupervisor` / `AgentRuntime` | 不把工具原始输出/全文复制进 PA；Amy 结果以最终 `assistant/message` 为准 |
| 活动审计 | `activity_event` | 活动流 | `src/activity` | 仅审计，不参与项目状态重建 |
| 个人长期记忆 | Memory Core（`personal_*`）；`space` 即受众范围，`trust_level`/`tainted` 为来源信任与污染标签 | 注入摘要/引用（仅 `trust_level != untrusted` 且 `tainted=false`） | 显式命令/提案/worker 规则；导入默认 untrusted+tainted 待审 | 项目知识不自动进入；外部/导入内容 fail-closed 不注入，用户收录/编辑/纠正后才准入 |
| 个人宪章 | `personal_charter_version`（按个人租户 append-only 不可变版本，单 active） | `/api/personal/charter` 当前内容+版本历史；`/api/personal/instance/manifest` 聚合导出 | `PersonalCharterService.create_version`（`base_revision` CAS，写 `PluginAudit`） | 次级于全局 SOUL 与安全/权限规则；按个人租户隔离；只经服务写入 |
| 个人实例包 | 上述个人事实源（宪章/设置/陪伴/记忆投影/个人账本）的只读聚合 | `GET /api/personal/instance/bundle`（`ametrine.instance.bundle.v1`） | `POST /api/personal/instance/import` 仅空实例恢复（默认 dry-run，应用需 `confirm=true`） | 非空实例 409 不覆盖；恢复记忆降为 untrusted 待审候选；失败清理半成品并恢复 preferences/Amy 字段 |
| ShareContract 产物合同 | `Artifact`（索引与文件）+ `BuildWorkspace`（owner 根）+ `ShareContract`（resource_type=artifact，meta 含 title/sha256/workspace_id） | `/api/share/contracts`（create/accept/revoke/rotate/capabilities）、`/api/share/access/contracts/{id}/artifact` 与 `/artifact/content` | `ShareContractService`（`src/share/service.py`）；跨租户读取 owner 工作区仅在短作用域 `activate_rls_tenant(...bypass=True)` 内并恢复 | 产物合同仅 `trusted_local_node` + `read`；访问必须持有效共享能力令牌并校验合同状态/密钥版本/act/clearance；文件走 `build.files.resolve_workspace_file` 防越界/符号链接；响应不泄露绝对路径；撤销/轮换/删除即时阻断；写审计 |
| ShareContract 项目合同 | `BuildWorkspace` + `PaProjectState`（+ `ShareContract` resource_type=project，meta 含 project_name/project_slug/workspace_id） | `/api/share/contracts`（create/accept/revoke/rotate/capabilities）、`/api/share/access/contracts/{id}/project` | `ShareContractService`（`src/share/service.py`）；跨租户读取 owner 工作区与项目状态在短作用域 `activate_rls_tenant(...bypass=True)` 内并恢复；brief 经 `build_project_brief` 预算截断，结构化状态经 `_public_project_state` 裁剪 | 项目合同仅 `trusted_local_node` + `read`；校验 workspace 属主且未归档/未删除；只暴露已确认项目 state、brief 与最多 5 条 active+fresh 裁剪理解（仅 id/kind/text/scope/verification），不含候选/stale/作者身份/原始会话/工作区绝对路径（brief/state 均过滤绝对/越界 changed_files，brief 排 stale）；条目数与单条长度受限；撤销/轮换/归档/删除即时阻断；写 `project_read` 审计（含 `understanding_count`） |
| ShareContract 代理任务合同 | `PaTask` + `PaTaskReport`/`PaEvidence`/`PaAttention`（+ `ShareContract` resource_type=agent_task，meta 含 task_title/task_stage） | `/api/share/contracts`（create/accept/revoke/rotate/capabilities）、`/api/share/access/contracts/{id}/agent-task` | `ShareContractService`（`src/share/service.py`）；跨租户读取 owner 任务与报告/证据/注意力在短作用域 `activate_rls_tenant(...bypass=True)` 内并恢复；响应白名单裁剪 | 任务合同仅 `trusted_local_node` + `read`；校验任务 `tenant_id` 属主；只暴露任务标题/阶段/时间、最新非 adapter 报告摘要（≤1000 字）、最近 5 条证据摘要（无 ref/meta）与最多 5 条待处理注意力（无 details/response/reply_to）；不含 goal/context/context_refs/project_ref/origin/meta/事件时间线/绝对路径；撤销/轮换/删除即时阻断；写 `agent_task_read` 审计 |
| 记忆增量同步 | `personal_ledger`（append-only 账本尾部 `seq+hash`）+ `personal_memory_item` 投影 | `GET /api/personal/memory/sync?cursor=&limit=`（JWT）/ `GET /api/mobile/memory/sync`（设备令牌）；返回 `cursor/full/resync_required/has_more/truncated/items/deleted/events/head_seq` | `src/personal/sync.py` `MemorySyncService`；前端 `useMemorySync` 轮询并在变更时 invalidate `["personal"]` | 游标 `v1:<seq>:<hash16>` 绑定账本行哈希；物理擦除重链导致游标失配 → `full=true + resync_required=true` 强制全量重拉；增量按 `seq` 分页（≤500 条/页）只读派生无第二份变更表；`public_evidence=True` 仅公开证据投影；严格个人租户隔离；服务端可读明文，尚无 E2EE 云同步中继 |
| 上下文 taint 传播 | `Message.meta`（`context_refs/context_taint`）、`PreparedAmyTurn.context_taint/history_taint`、`ContextSection`（trace 带 trust/tainted）、`PaTask.meta.context_taint` | `ContextResolver.resolve()` 返回 ref `trust_level/tainted` + 顶层 `taint`；Amy 回合 meta `context_taint`；记忆抽取 sources/evidence 继承 trust/taint | `src/context_taint.py` 纯函数 + `src/agent/context.py` + `src/build/context.py` + `src/amy/service.py` + `src/personal/{worker,pipeline,typed}.py` | url/attachment/local_file/local_dir/workspace_file 固定 untrusted+tainted；KB/build_artifact/build_session 为 caution；memory_item/personal_quote 继承记忆行且 untrusted/tainted fail-closed 403；section 按来源标级（用户偏好/记忆偏好 trusted、项目资料/KB 引用/history_seed caution、personal_memory 从 references 推导）；污染经历史消息/agent history_seed/任务 context_refs 传递；抽取候选若证据带 tainted/untrusted 或外部来源，强制待审 candidate（不自动收录/不注入）；caution 上下文使派生记忆降为 caution（仍准入但不进入可信共享） |
| ShareContract 记忆共享 | `PersonalMemoryItem` + `ShareContract`（resource_type=memory，meta 含 memory_scope/memory_ids）+ 共享能力令牌 | `/api/share/contracts`、`/api/share/access/contracts/{id}/memory` | `ShareContractService.access_memory`（`src/share/service.py`）：verify read 能力令牌 + clearance + owner RLS 短作用域查询 | 仅个人租户、trusted_local_node + read；默认共享全部当前有效可信未污染 `user_core` 记忆，或 `meta.memory_ids` 显式选中（1–100 条且均需有效/可信/未污染/user_core）；候选、caution/untrusted/tainted、relationship 空间与过期项不进入快照；响应裁剪为 id/memory_type/text(≤1000)/summary(≤300)/space/pinned/certified/updated_at，不含证据来源/账本/作者；上限 100 条并标 `truncated`；写 `memory_read` 审计，撤销/轮换/到期即时阻断；不写回双方记忆 |
| ShareContract 协作批注 | `ShareContractNote`（`share_contract_note`：contract_id/author_tenant_id/author_user_id/author_side/kind/body/status/resolved_by/resolved_at） | `/api/share/contracts/{id}/notes`（GET/POST）、`/api/share/contracts/{id}/notes/{note_id}/resolve`（POST）；project/agent_task 能力令牌快照含 `collaboration.open_notes` | `ShareContractService`（`src/share/service.py`）；成员校验复用 `TenantMember`，决议需提供方管理员 `CAP_SHARES_MANAGE`；快照裁剪最多 5 条 open、正文 ≤500 | 仅 project/agent_task 且合同 effective_status=active；两侧活动成员可列/增，仅提供方管理员可决议且仅限接收方 open 批注；撤销/过期/拒绝 409；不写项目日志/任务输入；响应不含 author tenant/user id；写 create/resolve 审计 |
| 个人实例非空合并 | `PersonalLedger`/`PersonalMemoryItem`/`PersonalCharterVersion`/`PersonalCompanion`/`User.preferences` + 导出包 `ametrine.instance.bundle.v1` | `POST /api/personal/instance/import`（`mode=restore|merge`，默认 restore） | `import_instance_bundle`（`src/personal/instance_bundle.py`）：`_merge_plan` 预检 + `_apply_merge_bundle`；`_cleanup_partial_merge` 只删本次新增 | 非空 merge 跳过 ledger（保本地单链）、memory 按类型/空间/正文去重并导入为 untrusted+tainted 待审、已有宪章/陪伴不覆盖只补缺、preferences 仅补缺失顶层键且排除 personal、settings 不改；重复合并幂等；失败保留既有数据；写 `instance_merge` 审计 |
| PAOS 评测基线 | 只读聚合 `PersonalLedger`/`PersonalMemoryItem`/`PersonalCharterVersion`/`ShareContract`/`CapabilityGrant`/`PaTask`/`BuildWorkspace`/`PaProjectUnderstanding` | `GET /api/paos/eval/baseline` | `src/paos/eval.py` `build_baseline` + `src/paos/controller.py` | 仅登录用户读取自己 personal/active 租户；不写库、不调用模型；返回 metrics（含 memory/understanding）+ 固定 6 检查项（charter/ledger/memory/contract/delegation/understanding_hygiene）+ score/status；确定性口径 |
| ShareContract 项目写协作（提案） | `ShareContractProposal`（`share_contract_proposal`：contract_id/author_tenant_id/author_user_id/kind/text/status/applied_log_id）+ `PaProjectLog`/`PaProjectState` | `/api/share/access/contracts/{id}/project/proposals`（POST 写令牌 / GET 读令牌）、`/api/share/contracts/{id}/proposals`（GET 成员）、`/api/share/contracts/{id}/proposals/{proposal_id}/resolve`（POST 提供方管理员） | `ShareContractService`（`src/share/service.py`）：`verify_capability(permission="write")` + clearance/workspace 校验；`resolve_proposal` 复用 `append_project_log`（dedupe `share-proposal:{id}`）重建状态；提案表 FK 级联合同 | project 合同需 `trusted_local_node` read 或 read+write；提案 kind∈项目条目类型、text 1–2000；提供方管理员接受才写 applied 项目日志并记 source contract/proposal，拒绝不写日志；重复决议 409；归档/撤销/过期即时阻断；响应不含 author 身份/token；写 submit/resolve 审计 |
| ShareContract 任务写入（任务输入） | `PaTaskInput` + `PaTaskEvent` + `PaEffect`（+ `ShareContract` agent_task read/read+write、meta 来源记录） | `POST /api/share/access/contracts/{id}/agent-task/inputs`（写令牌，`text` 1–4000 + 可选 `request_id`） | `ShareContractService.submit_agent_task_input`（`src/share/service.py`）：verify write + clearance + task 非终态；单事务写 Input（meta source/share_contract_id/author）/Event(`task/input_queued`)/Effect(`task_input`)/Audit | agent_task 合同需 trusted_local_node read 或 read+write；write 令牌才可提交；`request_id` 以 `share:{contract_id}:` 前缀幂等返回同一输入；终态 409；响应不含内部 meta/作者身份；撤销/轮换/过期即时 401/403；复用既有 effects worker 驱动执行，不直接调 supervisor |
| Agent MCP 网关 | 共享 `build_runtime_context`（个人上下文/记忆偏好/活动/项目 brief）；协议响应不写库 | `POST /api/agents/{id}/mcp`（JSON-RPC 2.0 initialize/tools/list/tools/call） | `AgentMcpGateway`（`src/capability/mcp.py`）按委托令牌 scope 逐工具准入 | 仅接受 `agent_delegation` 委托令牌并强制 `required_agent_id`；无/错/撤销/过期返回 401/403；缺 scope 返回 `isError` 不泄漏数据；每次工具调用写 `PluginAudit(profile="agent-protocol")`；协议响应裸 JSON-RPC 不套 `{code,message,data}` 信封 |
| Agent Card / 委托令牌 | `PersonalCompanion`（派生 Agent Card，不另建表） + `CapabilityGrant`（`meta.kind=agent_delegation`） | `/api/agents`、`/api/agents/{id}/delegations`、`/api/agents/{id}/me` | `AgentRegistry`（`src/capability/agents.py`）构造 act/meta 并调用 `CapabilityService.issue`；撤销走 `revoke_jti`/批量置 revoked | 仅个人租户；scope 固定允许 `pa:agent`/`build:context`/`build:project`、audience `build.runtime`、TTL≤7200；禁止通配符/越权父链；`required_agent_id` 在动作边界校验 act 含 instance+agent；归档陪伴禁新签；撤销即时生效 |

## 2. 2026-12-28 PA 结构收敛

- `src/pa/service.py` 保留 `PaTaskService` 兼容 facade（导入路径、方法、全部 helper re-export 不变）。
- 实现按变化原因拆分：
  - `src/pa/common.py`：常量、序列化、`resolve_active_task` 等无状态 helper。
  - `src/pa/work_items.py`：任务生命周期/阶段/控制/查询/Amy 提案。
  - `src/pa/dispatch.py`：workspace/worktree 解析、派发、`primary_session_for`、主会话消息与派发槽位。
  - `src/pa/attention.py`：注意力/通知/回答闭环。
  - `src/pa/reports.py`：报告/证据/输入/effect/health/导出/提示词版本/Amy 记忆写入。
  - `src/pa/events.py`：任务时间线单 writer。
- 项目列表 `PaProjectService.list_projects` 改为固定次数批量查询（workspace/state/checkpoint/候选/注意力/会话一次分组），`get_project` 的会话与 checkpoint 由列表查询后映射，无逐会话查询；Mobile/Amy 项目上下文复用同一 service。

## 3. 兼容与退役清单（本轮只盘点/标注，不 drop 表列）

| 对象 | 现状调用点 | 处置 |
| --- | --- | --- |
| `PaTask.build_session_id` / `project_ref` | 旧任务兼容、部分 Controller/Mobile 读取 | 保留；新代码优先 `workspace_id`/`session_id`；模型与文档标 legacy/deprecated，后续迁移后移除 |
| `PaTask.network` | 旧 payload 兼容校验（`_normalize_task_network`） | 保留字段；dsh 原生 permission 不再消费 allowlist |
| `PaPromptVersion` / `/api/pa/prompts*` | `reports.py` 提示词版本 API、PA 测试 | 保留兼容；前端已无入口，标 legacy 候选（后续确认无调用再清理） |
| `PaSource` / `PaTrigger` / `PaPolicy` | `proactive.py` + PA 路由 + 测试 | 保留（主动信息/跟进功能在用）；`PaTrigger` 同时被 `project_followup.py` 复用 |
| `PaEffect` | `reports.py` `enqueue_effect`/`claim_effect`/`process_effect`，任务输入入队 | 保留并接线生产 worker（M5-T2）；不是死表 |
| `PaNotification` | `attention.py` + `mobile/push.py` | 保留（通知 outbox 在用） |
| `PaEvidence`（task_id 绑定） | 报告/预检/证据收集在用 | 保留；项目级证据以 checkpoint/log 为源 |
| `PaTaskInput` 排队输入 | `enqueue_task_input` + M5 effect worker | 保留；M5 接通自动投递 |
| 旧 `/api/pa/*` 与 `/api/mobile/*` 路由 | 现有桌面/移动端/测试 | 不删除；`/api/pa/prompts*` 文档标 legacy，接口保持兼容 |
| `PaTaskEvent` | 任务时间线 API 兼容 | 保留；统一由 `pa/events.py` 写，不再散落直插 |

## 4. 约束

- 新写入项目知识必须经 `project_state.append_project_log`；需要幂等时提供 `dedupe_key`。
- 项目理解簇（`pa_project_understanding`）只是 `pa_project_log` 的派生投影，可由 `POST /api/pa/projects/{workspace_id}/rebuild` 完整重建；claim 生命周期变更经 `UnderstandingService` 追加 understanding 事件；LLM 蒸馏只能写 candidate，不得自动 active 或并入 brief/共享；stale 是由依赖文件哈希派生的状态，不静默删除/改写历史日志；不把项目理解复制进个人记忆/账本。
- 新写入任务时间线必须经 `pa/events.append_task_event`（或 `PaTaskService._append_event`）。
- 新项目投影不得直接查询 `BuildSession` 并按 workspace 裸返回；走 `PaProjectService` viewer-scoped 方法。
- 隐藏 Amy 会话（`meta.surface="amy"`）默认不进入 Build 列表、项目主会话候选与项目列表 checkpoint；纯问答不生成项目 checkpoint。
- 个人宪章只经 `src/personal/charter.py` 的 `PersonalCharterService` 追加版本；不得直接改写历史版本或绕过租户校验。注入顺序恒为 SOUL 公共基线 → 可选个人宪章（次级）→ 安全/上下文规则。
- 实例清单（`ametrine.instance.v1`）只聚合权威源与既有导出入口，不复制第二份长期记忆/账本；导出内容不得包含密码、令牌等秘密字段。
- 实例包（`ametrine.instance.bundle.v1`）导出事实源内容用于离线携带；导入只允许目标个人实例为空（无账本、无记忆、无宪章、无自定义陪伴；默认 Amy 允许存在）：先完整预检（ledger 哈希链/记忆 dry-run/宪章/陪伴/设置），再按 ledger → memory（追加恢复 trace，记忆为 untrusted 待审候选）→ charter → companions → settings/preferences 应用；任何失败按 tenant_id 清理本次写入、恢复原 preferences 与默认 Amy 字段，不留半成品。
- Agent Card 由 `PersonalCompanion` 派生且 `card_sha256` 为卡片核心字段 canonical sha256；委托令牌只在 `CapabilityGrant` 账本保存（meta 记 agent/instance/reason），不新建平行身份或令牌表；`GET /api/agents/{id}/me` 只接受 capability token 并以 `required_agent_id` 校验，既有的 runtime token（`act=runtime:<sid>`）不受影响。
- 记忆来源信任：`trusted`（user_stated/user_confirmed/corrected）、`caution`（内部推断）、`untrusted + tainted`（外部来源 web/url/file/tool/connector/external/imported/third_party 或 origin=imported）。准入是数据层 fail-closed：`retrieval._active_items` 排除 untrusted/tainted；导入的 active 记忆降为待审 candidate；用户收录候选或编辑/纠正记忆会置为 `trusted + tainted=false`。`space` 是唯一受众字段（user_core / relationship / workspace / project），不新增平行 audience 字段。
- 上下文信任/污染：显式上下文引用、附件与对话历史携带 `trust_level`/`tainted`，并在注入 trace、消息 / turn meta 与抽取证据间传播；`tainted=true` 一律归一化为 `untrusted`，污染回合或任务上下文产出的记忆候选隔离为待审，不自动收录、不进入注入与共享；`caution` 上下文只降级派生记忆信任，不标记污染。
