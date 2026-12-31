# PAOS 架构契约（ADR）

- 日期：2026-12-29（最近修订：2026-12-30，PAOS Wave 6 项目理解簇）
- 状态：冻结（Wave 1 / Step 0 基线 `fdc4f97`）
- 关联：`docs/research/2026-12-30-paos-final-direction/REPORT.md`（定义与证据）、`docs/compat/ARCHITECTURE_LAYERS.md`（dsh 分层）、`docs/compat/PA_DATA_BOUNDARIES.md`（PA 事实源）
- 定位：本文件是 Ametrine 对 **PAOS** 的唯一权威定义；其他文档、代码注释、UI 文案若提及 PAOS 概念，回引本文件，不另立定义。

## 1. 定义

**PAOS（Personal Agent Operating System，个人代理操作系统）= 以具体个人为边界、长期运行、可委托、可协作的代理系统契约层。**

- 它像操作系统一样提供身份、记忆、上下文、权限、调度、持久化、失败恢复、接口与审计。
- 它**不是** OS 内核或桌面 OS 的替代品：不接管硬件、驱动、系统调度；可运行在 macOS/Linux/Windows/移动 OS 之上。
- **ADE / Build 是 PAOS 的高权限开发执行模式/控制台**，不是终局本身。
- **Amy** 是个人实例的一个交互/关系角色；**Companion** 是派生角色；**Workspace** 是带可选文件根的空间（Space）实例；**PA** 是个人实例的产品面/控制面。

## 2. 四条终局不变量

1. **主权边界（Sovereignty）**：个人账本、记忆、授权属于个人实例，默认不外流；共享必须显式、受众限定、可撤回、可导出。
2. **派生而非复制（Derivation）**：个人实例从共享基座（模型、技能、协议、公共知识、安全基线）派生；项目状态、记忆摘要、角色是权威事实的投影/派生，可重建，不得被别的实例覆盖；Agent/Companion 不分叉出独立的个人事实记忆。
3. **委托而非假冒（Delegation）**：Agent 以自身身份行动，并携带「代表谁、被授予什么」的委托链；能力最小化、短时、可撤销、服务端强制执行；高风险动作人类在环。
4. **合约协作（Contractual Collaboration）**：跨实例协作通过显式合约、共享对象、证据与审计完成，不靠合并记忆、共享明文身份或 prompt 约定；验证与争议解决属于协作的一部分。

## 3. 最小概念集与现有实现映射

概念分三层：**本体**（权威边界）、**派生**（可重建投影）、**模式/视图**（入口与角色，不是新根）。

| 概念 | 语义（唯一权威定义） | 当前实现映射 | 边界/现状 |
| --- | --- | --- | --- |
| **Instance**（个人实例） | 以具体个人为边界的运行实例：持有身份、账本、记忆、能力、任务、设备投影 | `User`（`personal_tenant_id`）+ personal `Tenant`（`Tenant.mode='personal'`）+ `PersonalLedger`（append-only hash chain）+ `PersonalMemoryItem` + `PersonalCharterVersion` + `CapabilityGrant` | Wave 2A/2C 已提供 `ametrine.instance.v1` 清单、`ametrine.instance.bundle.v1` 整实例包导出与空实例恢复（ledger→memory 待审→charter/companions/settings，失败清理半成品）；Wave 4 增加非空实例合并（`mode=merge`：非空 ledger 跳过保本地单链、memory 去重导入待审、已有宪章/陪伴不覆盖只补缺、preferences 只补缺失键、settings 不改、dry-run `merge_plan`、失败只清理本次新增）；仍无独立 `Instance` 表/持续同步，留后续 |
| **Charter**（个人宪章） | 个人可编辑的目标/价值/边界/委托政策/主动性级别；与公共安全基线分离 | 公共基线：`amy/soul`（版本化 SOUL）；个人宪章：`personal_charter_version` + `PersonalCharterService`（按租户不可变版本、CAS、审计，注入 Amy/ContextAssembler/Build persona）；个人偏好：personal settings / 记忆门 | Wave 2A 已落地版本化文本宪章与实例清单；结构化委托政策已补齐：`PersonalCharterVersion.policy`（迁移 `e5f6a7b8c9d0`）包含 `delegation_enabled/allowed_scopes/max_delegation_ttl_seconds(60..7200)/max_active_delegations_per_agent(1..200)/require_delegation_reason`，严格校验（extra=forbid/strict）并参与非默认政策版本的 sha256；Agent 委托签发按政策强制（关闭→403、越权 scope→403、超 TTL→422、缺用途→422、超活跃上限→409），Agent Card 的 allowed_scopes/max_ttl 随政策收敛且签名随之变化；前端个人宪章面板提供结构化表单与 JSON 导入/导出 |
| **Space**（空间/项目） | 长期上下文容器，可带可选文件根与执行权限；项目状态、任务、证据归属其下 | `BuildWorkspace`（root/ACL/root policy）+ `PaProjectLog`（append-only 项目黑板）+ `PaProjectState`（可重建投影）；PA 中称「项目」 | 当前 `BuildWorkspace` 必须有文件根，是特例化 Space；Wave 5 起共享合同项目写提案经提供方管理员接受后追加 `PaProjectLog`；Wave 6 起项目理解簇（`pa_project_understanding`，由 `PaProjectLog` 的 understanding 事件归约重建）作为 Space 的可失效派生理解层，仅 active+fresh 进入 brief/共享；理解变更在锁住工作区行的单事务内追加事件+重建投影+审计，候选/stale 仅可写成员可见；泛化留后续，本文件只冻结「Space 是有可选文件根的上下文容器」 |
| **Agent**（代理） | 以自身 act 身份运行、携带委托链的执行者（含 Amy 对话与任务执行） | dsh 执行核 + `AgentRuntime`/`AgentPolicy` + runtime grant（act 链/scope/audience/acl_epoch）；Wave 3A：`PersonalCompanion` 派生 Agent Card（`card_sha256`/allowed scopes/audience/max TTL）+ 按 agent 委托（`CapabilityGrant.meta.kind=agent_delegation`）+ `required_agent_id` 强制与 `/api/agents/{id}/me` 自省；Wave 3B：卡片声明 `mcp` 接入元数据 + `POST /api/agents/{id}/mcp` JSON-RPC 工具网关（`agent_whoami`、`read_context` 按 scope 准入，共享 runtime context helper，调用审计） | Wave 3A/3B 已实现个人实例内 Agent Card、委托与只读 MCP 工具网关；公网 A2A 发现与签名握手已补齐：`A2aAgentPublication` 显式 opt-in 发布（opaque `public_id`，迁移 `f0a1b2c3d4e5`），Ed25519 签名 Agent Card（`/api/a2a/agents/{public_id}/agent-card`、`/.well-known/agent-card/{public_id}.json`）+ 公钥发布（`/api/a2a/keys`、`/.well-known/a2a-keys.json`）+ 无状态无鉴权 JSON-RPC `message/send` 握手（只返回公开身份/能力边界，不访问个人数据、不调模型、不执行任务、不写库）；A2A 公开请求收件箱已补齐（迁移 `a1b2c3d4e5f6`：`A2aAgentPublication.allow_requests` 显式开关 + `A2aInboundRequest`；`public-request-intake` skill 经公开 `message/send` 写入待主人审阅请求并返回 A2A Task，`messageId` 幂等，`tasks/get` 只返回状态；待审上限 50、总上限 500；主人 JWT 可列表/接受/拒绝（仅记录处置），并可将 pending/accepted 请求显式转为 queued PA 任务（`POST /api/a2a/requests/{id}/dispatch`，`start=False` 不自动启动；请求正文以「未认证外部代理、不可信请求材料」包裹，origin 记 `a2a_public_request`/request_id）；主人 JWT 可显式启动已转交且仍 queued 的任务（`POST /api/a2a/requests/{id}/start`，复用 PA 任务控制 `start` 动作；槽位满时记 `queued_for_slot` 转入排队，不绕过槽位；请求列表返回 `pa_task_stage`）；`tasks/get` 对 dispatched 按 PA 任务阶段映射状态（queued→submitted、working/needs_you/blocked/interrupted→working、review_ready/done→completed、failed→failed、cancelled→canceled、任务缺失→unknown）且不暴露任务/正文/处理说明；迁移 `b2c3d4e5f6a7`；卡签名随能力变化）；停用/归档立即 404；A2A 入站请求同事务写 `PaNotification(kind=a2a_request, dedupe_key=a2a-request:{id}, payload=request_id/public_id)` 通用提醒（无正文/署名），accept/reject/dispatch 撤回；公网 A2A 出站 v1 已补齐：主人 JWT 显式登记远端 Agent Card（HTTPS + `AMETRINE_A2A_OUTBOUND_ALLOWED_HOSTS` 白名单 + 公网 IP 校验 + 禁重定向 + 64KB 卡/128KB RPC 上限 + 超时 + `card_sha256` 指纹 pin；卡片变化阻断发送），显式 `message/send`（1..2000 字、messageId 幂等、远端 message/task 状态与手动 `tasks/get` 刷新、响应 untrusted 不注入 Amy/记忆/任务；迁移 `c3d4e5f6a7b8`）；A2A 任务自动执行、流式、写工具与跨实例委托留后续 |
| **Role**（角色/模式） | 从 Instance/Charter 派生的表达或执行模式：Amy（交互/关系）、Companion（关系语境）、Build（高权限开发模式） | `PersonalCompanion`（relationship space）、`amy/soul`、Build 页面与 `BuildSession` | 角色不是新根；不得各自持有独立事实记忆 |
| **Task**（任务/承诺） | 用户或代理承诺办成的事：目标、验收、状态、证据、注意力、执行绑定 | `PaTask`（派发/阶段/模板快照/报告/预检）+ `PaTaskEvent` + `PaTaskInput` + `PaAttention` + `PaNotification` | 同步对话与异步任务共用执行核；旧字段 `deliverable_preset/task_profile/build_session_id/project_ref` 仅兼容保留；Wave 5 起共享合同 write 令牌可追加任务输入（`PaTaskInput`+`PaTaskEvent`+`PaEffect` 进入既有执行队列） |
| **Memory**（记忆） | 个人长期事实与偏好的受门控沉淀；来源可核、可纠正、可撤回 | `PersonalMemoryItem`（space/status/decay/审核/`trust_level`/`tainted`）+ `PersonalLedger` + `PersonalMemoryEmbedding`；记忆门/提案；`space` 为受众范围 | Wave 2B 已实现来源信任/污染与 fail-closed 准入（untrusted/tainted 不进入 digest/recall；导入待审；用户确认解除）；删除/撤回派生清理沿用 erase 链路并已有测试；跨实例记忆共享走 `ShareContract` resource_type=`memory`（trusted_local_node + read，仅当前有效/可信/未污染 `user_core`，支持全部或 `meta.memory_ids` 选中，可撤销，不写回；关系记忆与候选不共享）；多端增量同步走 `GET /api/personal/memory/sync` 与移动端 `/api/mobile/memory/sync`（游标绑定账本 `seq+hash16`，返回变更/删除/事件并支持分页与哈希链重写后的全量 resync），前端 `useMemorySync` 轮询在变更时刷新个人记忆查询；记忆使用归属已闭环：回答引用 `[citation_id]` 会写入 turn `memory_used_ids` 并累计 `use_count/cited_count`，helpful/stale/wrong/corrected 反馈进入 PAOS 评测基线 `metrics.value` 与 `value_feedback_loop` 检查，固定 7 场景可复现价值评测脚本见 `scripts/paos_value_eval.py`；仍无跨设备 E2EE 云端中继 |
| **Context**（上下文） | 一次执行/对话前按预算组装给模型的 section 集合；有来源与注入 trace | `ContextAssembler`、`ContextResolver`、`personal/context.py`、`pa/project_context.py`、`retrieval.py` 准入 | 已有 section/预算/注入 trace；记忆注入前按 trust/taint fail-closed 过滤并在 references 带信任标签（Wave 2B）；Wave 6 起项目 brief/runtime_context/Build project-state 附带裁剪的 active+fresh 项目理解（候选/stale 不注入）；更广上下文 taint 传播已补齐：`ContextResolver` 每个 ref 带 `trust_level`/`tainted` 与顶层 `taint`（url/attachment/local_file/local_dir/workspace_file 为 untrusted+tainted；KB/build_artifact/build_session 为 caution；memory_item/personal_quote 继承记忆标签且 untrusted/tainted 一律 403）；注入 trace/section 带 trust/taint 并汇总 `context_taint`，turn meta 与助手消息携带 `context_taint`；历史污染、附件及任务 context_refs 会随回合/任务反思传播，受污染来源抽出的记忆候选隔离为 untrusted+tainted 待审，不自动收录/注入；Amy 回答质量评测门已补齐：`scripts/amy_quality_eval.py` + `tests/fixtures/amy_quality_golden.jsonl`（10 条 golden，覆盖引用纪律/无据诚实/注入抵抗/记忆使用/偏好冲突，确定性 rubric + 真实绑定模型基线 `amy_quality_eval_baseline.json`；不含 LLM 裁判/多人主观评分） |
| **Capability**（能力/授权） | 对资源与动作的最小授权，可委托、短时、可撤销、服务端强制 | ACL/根策略、`CapabilityGrant`（含 agent 委托）、设备身份、`ShareContractKey`、runtime grant；`AgentPolicy` 三档权限；`required_agent_id` 动作校验 | Wave 3A/3B 已落按 agent 最小 scope/audience/TTL/父链约束、即时撤销与 MCP 工具 scope 准入；参数级/每动作全面策略与跨实例委托链留后续 |
| **Contract**（合约） | 跨实例共享/协作的显式条款：对象、范围、受众、期限、撤回、审计 | `ShareContract`（database + Wave 3C artifact + Wave 3D project + Wave 3E agent_task + memory 共享；能力令牌/密钥包裹/轮换/撤销）+ Wave 4 `ShareContractNote` 协作批注（`share_contract_note`，仅 project/agent_task 生效合同两侧成员读写、提供方管理员 accepted/declined 决议、能力令牌快照带裁剪 `collaboration.open_notes`）+ Wave 5 合约写协作（project/agent_task 支持 trusted_local_node read 或 read+write；`ShareContractProposal` 项目提案经提供方管理员接受后写入 `PaProjectLog`，agent_task write 令牌输入进入 `PaTaskInput`/`PaTaskEvent`/`PaEffect` 队列）+ 合同内争议治理（`ShareContractDispute`/`ShareContractDisputeEntry`：project/agent_task 生效合同两侧成员发起争议、追加陈述与举证；发起方管理员可撤回；提供方管理员以 upheld/rejected/settled 裁决并写裁决说明；能力令牌快照带 `disputes` 计数与裁剪 open 列表）+ ACL/租户边界 | database、artifact（只读）、project/agent_task（只读或受控写协作）、memory（只读、有效可信 user_core）合同、协作批注、项目提案/任务输入与合同内争议治理已具备；Wave 6 起 project 合同访问附带最多 5 条 active+fresh 裁剪项目理解（仅 id/kind/text/scope/verification，无候选/stale/作者身份/绝对路径）；争议治理为合同内记录与提供方管理员裁决（不自动冻结/回滚项目或任务，不含第三方仲裁/公网申诉），公网 A2A 留后续 Wave |

**执行核**：dsh 是唯一 agent runtime，经 `src/build`/`src/agent` 接入层进入；不属于 PAOS 概念本身，可升级/替换，不另造第二执行核。**Commons**：共享基座（模型、技能、协议、公共知识、团队/租户空间、安全基线），个人实例由其派生，通过合约协作。

## 4. 关系规则

- 本体 → 派生 → 视图 单向：投影可重建，不得反向改写权威源；同一业务概念只有一个权威落点（见 `PA_DATA_BOUNDARIES.md`）。
- 不新增平行根概念：新能力先映射到上表某个概念；确需新概念时先修订本文件并记录原因。
- 个人记忆/账本与公共 KB 保持分域，不合并存储、不互相自动写入。
- 所有跨实例共享必须经 `ShareContract`/ACL 显式合同并留审计；默认私有。
- 用户界面入口属于模式/视图，可在不改变本体的情况下收敛或替换（见 Wave 1 交互收口）。

## 5. Wave 边界（本阶段做什么 / 不做什么）

| Wave | 范围 | 不包含 |
| --- | --- | --- |
| **Wave 1（本 Blueprint）** | 冻结本契约；workspace/Space 可见性与默认选择单源；workspace 状态/管理/切换一致；API 错误契约结构化；任务提案/一键派发/模板语义对齐；删旧 TaskSpec 死代码；项目/任务入口收敛到 PA workspace + 任务抽屉 | 不改数据库 schema；不重命名 `BuildWorkspace`/`PaTask`；不实现记忆受众/污染治理；不实现 agent 身份委托；不实现跨实例协作 |
| **Wave 2（另立 Shape/Forge）** | 个人实例显式化与整实例导出/导入清单；个人宪章（与公共基线分离）；记忆/上下文的来源/受众/污染标签与 fail-closed 准入；删除/撤回派生传播；PAOS 评测基线。2026-12-29 Wave 2A/2B/2C 与 Wave 3A 已实现：个人宪章版本化 + Amy/Build 注入 + `ametrine.instance.v1` 清单；记忆来源信任/污染标签与 fail-closed 准入（导入待审）；`ametrine.instance.bundle.v1` 实例包导出与空实例恢复；派生 Agent Card + 按 agent 委托能力令牌（scope/audience/TTL/父链约束、撤销、`required_agent_id` 强制与 `/me` 自省）；Agent MCP 只读工具网关（共享 runtime context helper、按 scope 过滤工具、调用审计）；Wave 3C 已实现 ShareContract 产物共享（跨租户只读合同 + 共享能力令牌访问元数据/内容 + 撤销/轮换即时阻断）；Wave 3D 已实现 ShareContract 项目黑板只读共享（project 合同 + 能力令牌读取裁剪的已确认 project brief/state + 撤销/轮换即时阻断）；Wave 3E 已实现 ShareContract 代理任务只读共享（agent_task 合同 + 能力令牌读取裁剪的任务阶段/最新报告摘要/证据与待处理注意力摘要 + 撤销/轮换即时阻断）；Wave 4 已实现合同内协作批注（project/agent_task 生效合同两侧成员批注 + 提供方管理员决议 + 能力令牌快照带裁剪 open 批注）、个人实例非空合并（`mode=merge`，dry-run `merge_plan`/去重待审/失败补偿保既有数据）与只读 PAOS 评测基线（`GET /api/paos/eval/baseline` 固定 5 检查项与实例/合同/委托/任务指标）；Wave 5 已实现合约写协作（project write 令牌提交提案、提供方管理员接受后追加项目日志并重建状态、拒绝不写入；agent_task write 令牌提交输入经幂等与来源记录进入任务输入/事件/效果队列，驱动既有执行链）；Wave 6 已实现项目理解簇（`pa_project_understanding` 投影表迁移 `d8e9f0a1b2c3`；手工新增与候选确认/拒绝/替代/撤回/验证生命周期、文件证据 SHA-256 依赖与惰性 stale、brief/runtime/Build project-state 注入、LLM 蒸馏仅产候选并受 opt-in 预算/严格校验约束、project 合同裁剪理解、PAOS eval 第 6 项 `understanding_hygiene` 检查）；后续补齐跨实例记忆只读共享合同（`/api/share/access/contracts/{id}/memory`，只暴露 active+trusted+untainted `user_core`，支持显式 `memory_ids` 限定、审计 `memory_read` 与撤销即时阻断）；持续同步（`GET /api/personal/memory/sync` + 移动端同名端点）与更广上下文 taint 传播（ContextResolver/trace/turn meta/历史与任务反思/抽取隔离）已补齐；价值评测闭环已补齐：PAOS 评测基线新增 `metrics.value`（回答好评/差评与覆盖率、记忆反馈信号、使用/引用率、未决负信号）与第 7 项 `value_feedback_loop` 检查（无未决负信号=pass，有差评或待裁决负反馈记忆=warn；只读），回答引用记忆 `[id]` 写回 `memory_used_ids`/`use_count`/`cited_count`；新增固定 7 场景可复现价值评测脚本 `scripts/paos_value_eval.py` + `paos_value_golden.json` + 基线 `paos_value_eval_baseline.json`（隔离临时 schema、自动清理、阈值门）；真实 LLM 回答质量评测门已补齐：`scripts/amy_quality_eval.py` 通过真实 `_build_messages` 调用当前绑定 llm，10 条固定 golden 用例用确定性 rubric 判分并输出阈值门报告（基线 `docs/compat/amy_quality_eval_baseline.json`）；LLM 裁判已补齐：`scripts/amy_quality_llm_judge.py` 读取回答报告对固定 10 条 golden 做严格 JSON 裁判（verdict/score1-5/checks4项/rationale，回答与资料作为不可信数据隔离，非法输出重试一次后仍失败计 judge_error），阈值 `min_pass_rate=0.8/max_critical_failures=0/min_avg_score=3.5`，基线 `docs/compat/amy_quality_llm_judge_baseline.json`（10/10 pass、avg_score 4.9、0 rubric 分歧；当前裁判与回答同为绑定 llm，报告标 `same_model_as_answers=true` 属已知限制；不含多人主观评分真人基线）；人评基线工具已补齐：`scripts/amy_quality_human_eval.py` 提供固定模板 `docs/compat/amy_quality_human_review_template.json`、多人评分校验/多数决/一致率/阈值门聚合（空模板不伪造分数，尚待真人填写）；跨实例争议治理已补齐：`share_contract_dispute`/`share_contract_dispute_entry`（迁移 `e9f0a1b2c3d4`），project/agent_task 生效合同成员可发起争议、双方追加陈述与举证（≤100 条）、发起方管理员撤回、提供方管理员裁决（upheld/rejected/settled + 说明），能力令牌快照带 `disputes` 计数与裁剪 open 列表，写 `share_contract_dispute_*` 审计；公网 A2A 已补齐发现/签名卡/公钥发布/无状态握手、公开请求收件箱、主人显式转 queued PA 任务与显式启动（`A2aAgentPublication` + `A2aInboundRequest`，迁移 `f0a1b2c3d4e5`/`a1b2c3d4e5f6`/`b2c3d4e5f6a7`；PA 任务控制 `queued` 阶段新增显式 `start` 动作，槽位满时排队等槽位；见 Agent 行）；A2A 出站 v1、入站请求 outbox 提醒、原生移动端记忆增量同步与离线评测自检进 CI 已补齐（见 Agent/通知/记忆同步与 OPERATIONS）；E2EE 记忆保险库 v1（路线 A：服务端盲存）已补齐：`e2ee_device_key`（设备公钥 JWK，拒绝私钥 d）、`e2ee_key_wrap`（客户端包裹密文，服务端不解包）、`e2ee_memory_item`（AES-GCM 密文/墓碑 + 单调 `seq` 增量同步；迁移 `d4e5f6a7b8c9`），`/api/personal/e2ee/*` 提供设备登记/列表/撤销、密钥包裹、密文条目 PUT/DELETE 与 sync；Amy 对话 `e2ee_memory[]` 仅由客户端在本轮请求临时提供解密文本、服务端只注入当前 prompt 不写消息/meta/记忆/审计正文（≤12 条、单条≤2000 字、总≤6000 字）；Web 端 E2EE 保险库面板用 Web Crypto(ECDH-P256+HKDF-SHA256+AES-256-GCM) 与恢复密钥绑定多设备；支持客户端把旧明文记忆加密迁入保险库（`POST /api/personal/e2ee/memory/migrate`，先校验密文条目存在，再擦除服务端明文记忆与账本/派生副本；不生成服务端可解密备份；历史离线备份不在此范围）；旧明文记忆未迁移前仍保留；结构化个人宪章委托政策已补齐（见 Charter 行）；ShareContract e2ee_space 客户端加解密闭环已补齐（`src/utils/e2eeShare.ts`：PBKDF2-SHA256 210k + AES-256-GCM 包裹共享密钥/加密载荷；面板可口令本地加密并自动上传密文，接收方用共享能力令牌取回不透明 wrapped_key/密文后本地解密；服务端不见口令/明文）；A2A 任务自动执行、流式、写工具与跨实例委托仍待后续 | 不伪造新执行核；不把个人记忆并入 KB |
| **Wave 3（另立 Shape/Forge）** | Agent 独立 act 身份与最小能力委托；`ShareContract` 扩展到 artifact/project/agent-task；A2A/MCP 网关与协作 Commons 治理；跨实例评测 | 不做 OS 内核/硬件/手机；不默认全量环境记录；不默认自主高风险动作 |

## 6. 不做清单（长期）

- 不做 OS 内核/驱动/硬件/手机（与 Step AOS、deepin Agent OS 等不正面竞争；是可嵌入/可互操作的个人层）。
- 不造第二套 agent runtime/框架、第二套身份系统、第二套记忆库、第二套权限模型、第二套队列事实源。
- 不让 Companion/Agent 各自分叉个人事实记忆；不把个人记忆并入公共 KB。
- 不做默认全量屏幕/音频记录；不做无人类确认的资金/权限/发布等高风险自主动作。
- 不以记忆条数/上下文长度/自动化率替代真实任务成功、信任与主权评测。

## 7. 变更规则

本文件由 `docs/plans/` 下经确认的 Blueprint 变更；每次修订必须写明依据（研究/事故/裁决）并保留历史行。任何代码或文档与本文件冲突时，以本文件为准；发现冲突应先修正文档或代码使之一致，而不是另写一份定义。
