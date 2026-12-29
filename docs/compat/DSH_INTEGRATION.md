# DSH 集成契约（Phase 0 实测版）

状态：**已验证**，2026-12-15；内核更新与全量能力开放更新于 2026-12-28。
默认锁定版本：`@deepseek-ai/dsh@0.3.0-rc.2`（`config/dsh-lock.json`）；运行中实际生效版本由
`~/.ametrine/dsh/kernel.json` 的指针决定（分层与更新设计见 `docs/compat/ARCHITECTURE_LAYERS.md`）。
自检入口：`apps/backend/.venv/bin/python scripts/selfcheck_dsh.py`（不需要真模型、不碰真实 `DSH_HOME`；
`--runtime-dir <dir> --expected-version <ver>` 可验证任意已安装版本）。

这里是 Ametrine Build 与 DeepSeek Harness（dsh）之间的**契约**，不是设计愿景。
每条结论都有对应的自检项；升级 dsh 前先跑自检，任何一条变了都先改这里再改代码。

## 1. 依赖边界

dsh 是上游依赖，**不是 vendor、不是 fork**：

- 运行时安装到 `~/.ametrine/dsh/runtimes/<version>/`：`config/dsh-lock.json` 是仓库默认锁定版本，
  实际生效版本由内核层（`apps/backend/src/kernel/`）维护的 `~/.ametrine/dsh/kernel.json` 指针决定。
- 全局 `DSH_HOME` 为 `~/.ametrine/dsh/home`（装 profile / 控制桥 / 管理员插件管理）；
  会话 runtime 使用每用户 `~/.ametrine/dsh/home/users/u{id}`（与个人日常 `~/.dsh` 隔离）：
  `sessions/`、`attachments/`、`storages/` 落在用户目录内；`profiles/<name>/` 为全局 profile
  的元数据副本 + `node_modules` 只读链接 + 本地 `cordis.yml`（dsh boot 必写）；旧会话目录启动时幂等迁移。
  旧共享 DSH_HOME 下全局 `attachments/`、`storages/` **不迁移**（保留原位只读，不做破坏性移动）：
  新会话只写每用户目录；旧带图会话 resume 若仍引用旧全局附件，引用可能失效。
- 不修改安装目录里的 dsh 源码；Ametrine 的能力全部通过 **out-of-tree dsh bundle** 注入。
- 升级入口有两条、门禁只有一条：内核管理 API/界面（自动或手动）或 CLI 手动流程，都是
  安装新运行时到新目录 → 跑 `scripts/selfcheck_dsh.py` → 通过后才切换指针；失败保持旧指针并清理临时目录。
  禁止在旧运行时目录上原地打补丁。

## 2. 运行时与配置

| 项 | 值 |
|---|---|
| 运行时 | `~/.ametrine/dsh/runtimes/0.3.0-rc.2/node_modules/.bin/dsh` |
| `DSH_HOME` | 全局 `~/.ametrine/dsh/home`；会话 runtime 每用户 `~/.ametrine/dsh/home/users/u{id}` |
| 基础模板 | `sdk-preset`（`dsh-base` + `dsh-sdk-app` + `dsh-sdk-preset`） |
| 正式 profile | `ametrine-build`（`agent-preset-registry.default = standard`） |
| 插件开发 profile | `ametrine-build-dev`（`agent-preset-registry.default = cordis`，Creator preset） |
| SDK 传输 | newline-delimited JSON-RPC over stdio |
| 服务端标识 | `serverInfo.name = deepseek-harness-sdk-runtime`，`version = 0.0.1`（不参与协商） |

`--from-default-profile sdk-preset` 可以重复执行（已存在时不会覆盖）。
`--dump-config` 可离线校验 profile 合成；`--dump-config-schema` 在 0.3.0-rc.2 对 `insert:` 行会报
`unrecognized Loader tree carrier` 并以 1 退出，但 stdout 仍有完整 schema，**不作为门禁**。

## 3. SDK 协议（已实测）

```text
initialize            {cwd, provider, model, approvalRequests?, capabilities?.userQuestions?}
session/prompt        {sessionId, contentBlocks:[{type:"text",text}], timeZone?}
session/query         {sessionId, contentBlocks, timeZone?}      # 原生命令输入
session/resume        {sessionId, permissionMode?}
session/wait          {sessionId}                                # 等到本 turn 空闲
session.event         (server -> client 通知) {sessionId, event}
session.status        (server -> client 通知) {sessionId, status}
approval/request      (server -> client 请求) {sessionId, toolName, callId?, reason?}
user-question/ask     (server -> client 请求) {requestId, sessionId, questions}
user-question.cancelled (server -> client 通知)
shutdown
```

实测要点：

- `session/prompt` 只是把消息放进 agent inbox，**立即返回**；回答通过 `session.event` 推送，`session/wait` 等 turn 结束。
- 事件在 `assistant/message`、`tool/call`、`tool/result` 这一级聚合；工具调用与结果都可从 `session.event` 重建。
- `approval/request` 只有在 `initialize.approvalRequests = true` 时才会发；返回值实测 `{outcome:"allowed-once"}`。
- `user-question/ask` 只有在 `initialize.capabilities.userQuestions = true` 时才会发；回答必须是
  `{answers:[{id, selected:[label], custom?}]}`，每个 question id 恰好一次；跳过要回 `{cancelled:true}`。
- **没有 cancel / session-close RPC**。取消 = 终止该会话的 runtime 进程；之后 `session/resume` 能恢复已持久化会话，
  被中断的 turn 不会留下假的 assistant 消息。
- **没有协议版本协商**。升级 dsh 必须重跑自检，不能靠握手判断兼容。
- `sdk-preset` 每个进程只有一个默认 preset。Build（`standard`）与 Creator（`cordis`）必须用**不同进程**；
  用 launch patch 的 `agent-preset-registry.config.default` 选择。
- SDK 创建的会话日志落在 `$DSH_HOME/sessions/`，跨进程 `session/resume` 可用（已实测）。
- 会话 id 由调用方给出，可以是任意非空字符串；Ametrine 直接使用自己的 Build session UUID。

## 4. 模型路由

dsh 不直接持有 Ametrine 的 Provider 密钥。构建 runtime 通过 launch patch 注入一个 pi-ai provider 行：

```yaml
- insert:
    - id: llm-pi-ai-ametrine
      name: '@deepseek-ai/dsh-llm-pi-ai/provider'
      config:
        provider: ametrine
        displayName: Ametrine
        apiKeyEnv: AMETRINE_BUILD_TOKEN
        api: openai-completions
        baseURL: <Ametrine 本地网关>/v1
        models:
          - id: ametrine-build
            name: Ametrine Build
            contextWindow: 131072
            maxTokens: 8192
```

- 每个 runtime 进程拿到**独立的** `AMETRINE_BUILD_TOKEN`，绑定到 `(user_id, build_session_id)`。
- Ametrine 网关 `/api/build/gateway/v1/chat/completions` 校验 token 后，把完整 OpenAI payload
  （含 `tools`/`tool_choice`/流式）转发给当前 llm 绑定；用量记在 `inference_usage`，归属到该用户/会话。
- 网关向上游返回的内容不改写；工具调用、reasoning、usage、错误都原样透传。
- 网关对连接类瞬时错误（`httpx.TransportError`）自动重试：默认重试 2 次、退避基数 0.5s，
  可用 `AMETRINE_BUILD_GATEWAY_TRANSPORT_RETRIES` 与 `AMETRINE_BUILD_GATEWAY_RETRY_DELAY` 调整。
  单轮 `session/wait` 上限默认 6 小时，可用 `AMETRINE_BUILD_WAIT_TIMEOUT_SECONDS` 调整。
- 不使用 `OpenAICompatBackend.chat` 作为网关转发器：它只保留少量生成参数，会丢掉 `tools`。
  网关自己构造上游请求，但复用 `providers`/`crypto`/`usage` 的连接与记账逻辑。
- **OpenCode Go 的 Chat Completions 对 `assistant.tool_calls` 历史兼容性不稳定**
  （实测 0.3.0-rc.2 + `subq-savant-1.4-free`：上游可能以 `input/N/output: must
  be string` 拒绝工具历史；`reasoning_details` 也会因缺少 `provider_metadata` 被拒）。
  网关对 OpenCode Go **优先回放原生工具调用历史**（剥离 `reasoning_details` /
  `provider_metadata`、规范化 content），只有上游真的返回 400 时才自动把历史里的
  工具调用/结果改写为普通文字（`[tool call …]` / `[tool result …]`）重试一次。
  当前轮的 native tool 调用仍然有效。这是兼容层，不是协议保证；升级后要重跑自检并
  复测 Creator 的审批流。

## 5. Out-of-tree bundle

Ametrine 的 dsh 能力是一个标准 bundle：`apps/dsh-bundle`（包名 `@ametrine/dsh-bundle`），
manifest 使用 `dsh.bundle.patch`，只通过 profile 安装，不写进 dsh 安装目录。

行（rows）：

| 行 id | 作用 |
|---|---|
| `ametrine-context` | 注册 `ametrine_context` 工具，向 Ametrine 后端读取个人 brief / 今日活动 / 可选 `project` 段（项目状态 brief） |
| `ametrine-pa-task` | 注册 `pa_task_report` / `pa_task_attention` / `pa_context_read` / `pa_evidence_add`，把 PA 工作项状态转发到 `/api/pa/tools/*`；payload 可带 `task_id`，缺省解析当前会话活跃任务（无则明确 404）；需要 runtime token 的 `pa:agent` scope |
| `ametrine-project` | 注册 `ametrine_project_state` / `ametrine_project_update`，读写当前 Build 会话所属项目的状态与候选；需要 runtime token 的 `build:project` scope；`decision`/`constraint` 一律写候选，`note`/`open_loop`/`next_step` 才直接 applied |
| `ametrine-control` | 回环控制桥：把 `pluginManager` / `pluginMarket` 暴露给 Ametrine 后端（仅 127.0.0.1 + 每进程 token，仅管理员 Plugin Studio 调用；每步写操作服务端要求 `confirm=true` 并写审计） |
| `ametrine-stream` | 订阅 `agent/assistant-stream`，把 token/推理增量批量回传 `/api/build/stream`；只做显示，不落库 |
| `llm-pi-ai-ametrine` | 由 launch patch 注入的 pi-ai provider 行（不在 bundle 内写死地址） |

控制桥协议（仅后端内部使用）：

```text
POST http://127.0.0.1:<ephemeral>/call
Authorization: Bearer <AMETRINE_CONTROL_TOKEN>
{"method":"pluginManager.listBundles","args":[{}]}
-> {"ok":true,"result":...} | {"ok":false,"error":{"message":"...","code":"..."}}
```

- 插件启动时监听 `127.0.0.1:0`，把 `{port, token}` 写到 `AMETRINE_CONTROL_INFO` 指定的文件；
  后端等文件出现后再调用，绝不猜端口。
- 支持的方法白名单：`pluginManager.listPlugins/listBundles/readBundleDetail/listVersionExemptions/
  setVersionExemption/setPluginEnabled/setBundleEnabled/installBundle/removeBundle/updateBundle/
  listVersions/waitForInstall/cancelInstall`；`pluginMarket.listIndexes/search/entry/readEntryDetail`。
- 插件管理是**全局 profile** 操作。Ametrine 只允许管理员通过 Plugin Studio（control bridge）修改；
  所有写操作请求必须带 `confirm: true`（`approved_builds` 非空还需 `confirm_build_scripts: true`），
  服务端强制校验并把确认标记写入 `PluginAudit.detail`。
- 会话 runtime 的 standard / Creator (`cordis`) preset 均通过 overlay 移除
  `tool-plugin-manager` / `tool-plugin-market`；Creator 会话仅管理员可建，不再在会话内自装插件。

### 5.1 项目连续工作桥（PA × Build）

- runtime token 绑定 `(user_id, session_id, workspace_id)`，非 Creator Build 会话的 grant 带 `build:project` scope；`/api/build/project-state` 与 `/api/build/project-update` 只接受 `build:project`，无 scope 403，跨会话/跨用户/跨项目 404。
- `/api/build/context` 的 `project` 段与 `/api/build/project-state` 只返回已确认项目 brief（`<project_state>` 数据包装，含 revision），不包含候选；Build 会话首轮及 revision 变化时由 `project_context.brief_for_session` 注入并记录 `session.meta["pa_state_revision_injected"]`。项目可在 Build 面板或 `PUT /api/pa/projects/{id}/brief-settings` 关闭 brief 注入；`GET /api/pa/projects/{id}/brief-preview` 提供只读预览（同样不含候选/密钥，受字符预算限制）。
- `/api/pa/tools/*` 可用 `task_id` 明确归属同一会话内的历史/其他工作项；不传时优先 `session.meta["pa_active_task_id"]` 或最新非终态任务，不把工具结果误绑到已终态任务。
- 项目状态与个人 Memory Core 分离：只有显式确认的「记住到个人记忆」调用现有 MemoryProjection 写入并留审计，来源记录为 `project:<workspace_uuid>:log:<log_id>`；brief 不自动回灌个人记忆。
- 主会话操作：`POST /api/pa/projects/{id}/messages` 与 `POST /api/mobile/projects/{id}/messages` 只向项目主会话或同项目合法非 creator/未归档会话发送消息，写 `work_item_event` 与审计（不记录正文全文）；工作项 ready/done 时自动收集 checkpoint/测试/产物证据（`meta.auto=true` 的产物证据不当作报告显式声明的交付物进入 preflight）；项目未决项/下一步可生成 `project_followup` trigger（默认只进入观察/待派发收件箱，不自动创建任务）。

## 6. 会话生命周期（Ametrine 侧）

- 每个活跃 Build 会话一个 dsh runtime 进程（`EngineSupervisor`）。这样取消一个会话不会影响其他会话。
- 进程启动 → `initialize` → 如果会话已存在则 `session/resume` → `session/prompt`。
- `session.event` 归一化后写 `build_event`；`assistant/message` 同时更新会话最后回复。
- `ametrine-stream` 把 token 级 `text-delta` / `reasoning-delta` 每 80ms 批量 POST 到后端内存缓冲；
  前端每 250ms 读取 `/api/build/sessions/{id}/live`。最终以 `assistant/message` 事件为准，
  增量缓冲在段结束、取消、失败和启动新 turn 时清空。重启不会留下半截正文。
- `approval/request` / `user-question/ask` 落 `build_interaction` 并暂停等待用户；用户回答通过 API 回传；等待超时由 `AMETRINE_BUILD_INTERACTION_TIMEOUT_SECONDS` 配置（默认 1800s），超时后记录 `timed_out` 并返回 cancelled。
- 取消：先向 dsh 发 `shutdown` 触发其 agent/job teardown，超时再按进程组 + 后代 PID 清理进程树（dsh 的 subprocess-local 会把 bash 放进 detached 进程组）；标记 run `cancelled`、取消排队输入、保留已产生的部分事件；下次提示自动 resume。
- 输入队列：运行中提交的消息按 `build_input` 落库（`queue` 排队，当前 turn 结束后按 FIFO 在同一 runtime 继续；`steer` 调用 `session/prompt` 进入 dsh inbox）；重启时活跃 run 标 `interrupted`，不自动重放，用户显式点「继续」才在同一 dsh 会话中带恢复提示续跑。
- 进程退出/崩溃：保留会话与事件，状态置 `failed`，下一次提示重新启动并 resume。
- 构建产物：每轮结束后扫描 workspace 中新增/修改的文件，登记 `artifact`；不把文件内容塞进 DB。
- 后台 job：session.event 的 `job/registered` / `job/settled` 落入 `build_event` 供 UI 展示；结束后台 job 由 out-of-tree bundle 插件 `ametrine-jobs` 长轮询后端命令端点后调用 dsh 自己的 `ctx.jobs.kill`；空闲回收遇到运行中 job 会延后。

## 7. 已知限制（0.3.0-rc.2）

1. 无 cancel RPC；只有进程级取消。
2. 无协议版本协商；只能靠锁版本 + 自检。
3. `--dump-config-schema` 对合成树的 `insert:` 行报错（stdout 可用）。
4. 一个进程一个默认 preset；Creator 与 Build 必须分进程。
5. 插件 UI（`client.js` slots）不在 Ametrine Shell 内渲染；V1 只接引擎插件，不接 dsh Web 的 UI 插件。
6. 插件市场需要显式配置索引；默认没有索引，不训练模型去猜。
7. `pluginManager` 修改的是 profile 全局状态，不存在“按用户隔离”的插件安装。
8. OpenCode Go 的原生工具调用历史兼容性不稳定（见 §4），网关先尝试原生历史、在 400 时自动降级为文字重试。
9. Ametrine Build 页面的 token 级增量走内存轮询（250ms），最终消息仍来自 step 级
   `session.event`；断线/刷新时只显示已完成的消息。
10. 控制桥每次操作会启动一个真实 dsh runtime；`pluginManager` 的 HMR 应用结果
    与 `application: restart-required` 都以 dsh 返回值为准，Ametrine 不重新解释。
11. 后端重启后，没有活 runtime 的 `running/waiting` 会话会在启动时收尾为失败并附原因；
    前端不会再永久停在「运行中」。
12. Build 的 gateway token、runtime 进程表、审批 Future 与 token 级增量都在后端进程内存里。
    多 worker 部署时必须让同一 Build 会话粘到同一个 worker（或后续换成共享 token/队列）；
    当前默认的单 worker 本地部署不受影响。
13. 权限与文件围栏使用 dsh 原生 `dsh-permission-presets` / `dsh-sandbox-local` /
    `dsh-bash-sandbox` / `dsh-fs-sandbox`；Ametrine 不再包裹外层 Seatbelt、代理或 Git
    凭据 broker。`read-only` / `workspace-write` / `danger-full-access` 三种 preset 由
    dsh 自己执行，宿主 SSH、Keychain、网络与 Git 配置由本机 runtime 直接继承。
14. 原生沙箱按 dsh 的语义只约束文件影响，不做网络隔离；本机管理员仍具全权。
15. 审批动作参数依赖 dsh 在 `approval/request` 携带 `callId` 且对应 `tool/call` 已落
    `build_event`；关联不到时前端禁用“允许一次”，服务端也拒绝批准。
16. Build 配额沿用聊天相同的字符估算口径（assistant/message 文本），不是精确 BPE token；
    日/月用量会把聊天 message 与 build_event 的 assistant/message 合并统计。

## 8. 升级流程

### 8.1 应用内（推荐）：手动 / 自动更新内核

- 管理员界面：设置 →「Agent 内核」；API：`/api/kernel/dsh`（`GET` 状态、`POST /check` 检查、
  `POST /update` 安装并切换、`POST /rollback` 回滚、`PUT /settings` 自动更新开关）。
- 手动更新：指定版本或最新版本 → 后台 npm 安装到临时目录 → `dsh --version` 核对 →
  `scripts/selfcheck_dsh.py --runtime-dir ... --expected-version ...` → 通过后移入
  `runtimes/<version>` 并切换 `kernel.json` 指针与 `previous_version`。
- 自动更新：`auto_update=true` 时后端启动/定期检查 npm `latest`；新版通过同一自检门禁才切换，
  同一版本失败后 24 小时内不重复自动尝试。
- 切换后接入层刷新 profile 状态；已运行会话保留旧进程，新会话/新进程使用新版本。回滚用
  `POST /rollback`（切回上一已安装版本，不重新安装）。旧运行时目录保留用于回滚。

### 8.2 CLI 手动流程（改仓库锁文件）

1. 改 `config/dsh-lock.json` 的 `version` 与 `runtime.dir`（新目录）。
2. 安装：`apps/backend/.venv/bin/python scripts/install_dsh.py`（读锁文件，幂等）。
3. 跑 `scripts/selfcheck_dsh.py`；任何一项失败就停，不改指针。
4. 通过后重启后端；`/api/build/status` 应报告新版本与 `ready`。
5. 保留旧运行时目录至少一个版本，回滚 = 改锁文件 / 清指针 + 重启。

## 9. 安全边界

> 本节每条声明都对应下面的测试/自检项；未实现或未验证的边界不写在这里。

- **dsh 原生权限**：Build 不再外层包裹 Seatbelt/代理/Git broker。session overlay 只配置
  dsh 原生 `permission` presets（`read-only + ask`、`workspace-write + ask`、
  `danger-full-access + never`），由 `dsh-sandbox-local`、`dsh-bash-sandbox`、
  `dsh-fs-sandbox` 和 `dsh-user-approval` 执行；session/resume 通过原生 `permissionMode`
  同步当前选择。dsh 原生沙箱只约束文件影响，不限制网络；宿主凭据与网络由 runtime 直接继承。
  - 证据：pytest `test_session_overlay_uses_native_dsh_permission_presets`、
    `test_resume_forwards_permission_preset_to_dsh`、`test_capabilities_defaults_and_validation`；
    `scripts/selfcheck_dsh.py` 的 dump-config 与真实运行 `sandbox/mode` / `approval/policy` 断言。
- **每用户 DSH_HOME 隔离**：会话 runtime 使用 `~/.ametrine/dsh/home/users/u{id}`；
  `profiles/<name>/` 是全局 profile 的元数据副本 + `node_modules` 只读链接 + 本地
  `cordis.yml`；旧会话目录启动时幂等迁移，profiles 仍只读可用。
  - 证据：pytest `test_user_dsh_home_isolates_sessions_and_links_profiles`、
    `test_legacy_sessions_migrate_into_user_dsh_home`。
- **runtime 环境继承宿主终端**：`_runtime_env` 直接透传用户 shell 环境（HOME、PATH、
  SSH_AUTH_SOCK、代理与 Git 配置），只清掉旧的 `DSH_*`/`AMETRINE_*` 与 build broker 变量后
  注入本次会话的 `AMETRINE_BUILD_TOKEN`/URLs；不再有 `sanitized_env` 子进程 allowlist。
  - 证据：pytest `test_runtime_env_inherits_host_terminal_env`、
    `test_sanitized_env_uses_allowlist_and_home_override`（仅供非 runtime 辅助命令）。
- **全量原生工具面**：standard / `cordis` preset 完整保留 dsh 原生插件与工具（含
  `tool-plugin-manager` / `tool-plugin-market` 且不带 disabled 屏蔽）；会话 overlay 挂载
  dsh 原生 `plugin-market` 服务与索引；`preset_overlay.py` 只追加技能目录，不删除任何工具。
  Creator 会话（插件工坊 preset）创建仍仅管理员可建。
  - 证据：pytest `test_preset_overlay_keeps_all_native_plugins_and_enables_market`、
    `test_non_admin_cannot_create_creator_session`、
    `test_create_session_route_rejects_creator_for_non_admin`；`selfcheck_dsh.py` 两个 preset 的
    模型工具列表断言（均要求 `plugin_manager` / `plugin_market` 在场）。
- **内核更新门禁**：任何新版本都要先通过 `scripts/selfcheck_dsh.py` 才切换 `kernel.json` 指针；
  失败保留旧版本并清理临时安装目录；自动更新失败后 24 小时内不重复尝试同一版本。
  - 证据：pytest `tests/test_kernel_update.py`。
- **审批展示真实动作**：后端用 `approval/request.callId` 从 `build_event` 的
  `tool/call` 取回并解析参数写入 `payload.details`（`arguments`/`requested_mode`/`summary`）；
  前端卡片展示 command/file_path 与模式徽标，模型 justification 单列；缺 details 时
  “允许一次”禁用且服务端拒绝批准。
  - 证据：pytest `test_approval_payload_carries_real_tool_call_details`、
    `test_approval_payload_without_tool_call_has_no_details`；前端
    `ApprovalDetails.test.tsx`；`selfcheck_dsh.py` 的 `callId`/`toolName` 断言。
- **插件写操作二次确认与服务端校验**：Install/Enabled/Remove/Update/Rollback/
  MarketIndexes/Exemption 未带 `confirm: true` 返回 422；`approved_builds` 非空还需
  `confirm_build_scripts: true`；确认标记写入 `PluginAudit.detail`。索引 URL 拒绝私网/
  本机（422）；`update_bundle` 相对路径逃逸工作区 400；回滚前校验快照路径与 sha256，
  篡改返回 409。
  - 证据：pytest `test_plugin_write_routes_require_confirm`、
    `test_plugin_approved_builds_require_script_confirm`、
    `test_plugin_install_audit_records_confirm`、`test_market_url_validation_blocks_private_and_accepts_public`、
    `test_update_bundle_rejects_path_escape_400`、
    `test_rollback_rejects_tampered_snapshot_409`；前端 `pluginConfirm.test.ts`。
- **并发与生命周期**：`start_turn` 锁内占位；同会话并发只启动一个 runtime，第二个收到
  “正在运行”（API 409）；活跃 run 上限在 `BuildService.reserve_run()` 的 DB 事务内对用户行
  `SELECT … FOR UPDATE` 后计数并插入，失败回滚，跨会话并发不会超发（普通用户默认 2 个 run）；
  新建会话在同一事务内校验每用户会话数上限（默认 10，`AMETRINE_BUILD_MAX_SESSIONS`）；取消杀进程
  并撤销网关 grant；删除会话清理对应 dsh 会话日志、保留工作区文件。
  - 证据：pytest `test_start_turn_reserves_session_and_cancel_cleans_up`、
    `test_reserve_run_is_atomic_across_sessions_default_two`、
    `test_reserve_run_admin_is_exempt_from_active_limit`、
    `test_build_session_limit_default_and_admin_exemption`、
    `test_create_session_enforces_limit_in_transaction`、
    `test_delete_session_removes_dsh_logs_but_keeps_workspace`；`selfcheck_dsh.py` 取消/resume 章节。
- **配额与并发上限**：统一配额口径把聊天 `message` 与 Build 的网关 `inference_usage` 合并统计；
  Build 只从 `inference_usage`（`role='llm'` 且 `conversation_id` 关联 `build_session`）取数，
  不再统计 `build_event.assistant/message`，直连 token 请求与 dsh turn 走同一条记账路径，
  provider 未回报 usage 时按字符估算补齐；Build 消息与网关双点校验配额，超额 429；网关每用户
  并发（默认 2，`AMETRINE_BUILD_GATEWAY_MAX_CONCURRENCY`）与速率（默认 120/分钟，
  `AMETRINE_BUILD_GATEWAY_RATE_PER_MIN`）超额 429；管理员豁免。
  - 证据：pytest `test_period_usage_sql_counts_build_inference_usage_only`、
    `test_enforce_user_quota_429_and_admin_exempt`、
    `test_gateway_direct_requests_grow_quota_and_finally_429`、
    `test_gateway_estimates_usage_when_provider_returns_none`、
    `test_gateway_concurrency_gate_limits_third_route_and_admin_is_exempt`、
    `test_gateway_rate_gate_rejects_burst`、
    `test_build_concurrency_limit_and_admin_exemption`、
    `test_build_message_route_quota_gate`、
    `test_gateway_quota_exhausted_returns_429`。
- **状态/上下文/密钥收口**：非管理员 `/build/status` 不含 `active_runtimes` 等内部字段；
  停用账号 `/build/context` 403；`.env`/`ametrine.log` 0600 且日志脱敏；dsh 子进程不继承
  Ametrine 的数据库口令、加密主密钥与 Provider API Key。
  - 证据：pytest `test_build_status_hides_active_runtimes_for_non_admin`、
    `test_build_context_rejects_inactive_account`、`test_env_and_log_are_owner_only`、
    `test_log_redaction_masks_db_password_and_secret_key`。
- **网关与控制桥 token**：都是每进程随机值，不落库、不进日志；控制桥只绑 127.0.0.1，
  Ametrine API 侧再做管理员/所有权校验；远端 Provider 密钥只在 Ametrine 进程内解密，
  dsh 只看到本地网关地址与绑定 user/session 的短期 token。
  - 证据：`selfcheck_dsh.py` 的 Bearer token 与控制桥 token 断言；pytest
    `test_approval_payload_without_tool_call_has_no_details` 等网关与路由回归。
- **PA 项目桥边界**：项目内容以数据包装（非指令）进入 brief/Amy 上下文；候选条目不进 brief，agent 的 decision/constraint 只写候选、用户确认后才应用；checkpoint 仅存摘要与结构化事实并脱敏凭据，不复制完整 transcript；项目内容提升到个人记忆必须 `confirm=true` 并写审计。
  - 证据：pytest `tests/test_pa_project_fusion.py`、`tests/test_pa_project_sync.py`、`tests/test_pa_project_m4.py`；`selfcheck_dsh.py` 断言 `ametrine_project_state` / `ametrine_project_update` 注册。

## 10. Amy agent surface（2026-12-28 起）

Amy（`/api/chat` surface=amy）默认由同一个 dsh 执行核运行；不是精简版工具集，机制与 Build 一致：

- **隐藏会话绑定**：每个 Amy 线程惰性绑定一个隐藏 `BuildSession`（`meta.surface="amy"`、`conversation_id`、属主=对话用户）；`Conversation.meta.agent_session_id` 保存指针。隐藏会话不出现在 `BuildService.list_sessions` 默认列表、不作为项目主会话候选；纯问答不写项目 checkpoint（有产物/改文件/关联工作项才写并标 `source.surface="amy"`），审批/提问仍进统一注意力。切换项目或删除线程会归档旧隐藏会话并回收空闲 runtime。
- **工作区解析**：`ChatRequest.project_id`（校验权限/非归档）→ 消息中项目名/slug 唯一精确命中（多命中 422，不猜）→ 用户私有默认工作区（`meta.agent_default=true`，不出现在 PA 项目列表）。
- **完整预设 + 配置政策**：Amy 与 Build 共用 dsh `standard` preset（含 `tool-web`/`tool-bash`/`tool-fs`/skills/plugins/subagents/compaction 等）；`AgentPolicy` 只通过 overlay 给对应 preset 行加 `disabled: true`、或经 `AMETRINE_AGENT_BUNDLE_TOOLS_DISABLED=1` 让 bundle 工具在注册前跳过，不删除任何工具声明；政策禁用的行在 preset 中找不到时 fail-closed。默认 `mode=agent`、全部工具组启用、`permission=workspace-write`、`approval_policy=ask`、`fallback_on_unavailable=chat_degraded`、模型复用 `build` 角色；`danger-full-access` 需要管理员同时提高 `max_permission` 上限。
- **配置入口**：`GET/PUT /api/agent/policy`（管理员策略，`agent_setting` 单行表）、`PUT /api/agent/preferences`（用户在允许时切换 agent/chat）、`GET /api/agent/health`（健康快照，普通用户只看到自己队列且不暴露 worker 详情）。设置页「Amy 智能体」面板展示 runtime/build 绑定状态、工具组开关、权限/审批/回退策略与队列健康。
- **上下文与指令**：Amy SOUL 内容注入 dsh `persona` prefix（`preset_overlay.preset_block(persona_prefix=...)`）；偏好/个人记忆/项目确认状态/KB 引用/历史 seed 由 `ContextAssembler` 组装为数据块，带每轮 `agent_injection_trace`（只存来源 id/版本/长度/截断/短哈希，不含正文或密钥）。工具/网页/KB/项目内容一律按资料而非指令。
- **流式与交互**：turn 走 `AgentRuntime`（封装 `EngineSupervisor`）与 `AgentRuntime.iter_run_events`；SSE 新增 `agent_mode`、`agent_run`、`tool_call`、`tool_result`、`interaction`、`interaction_closed`、`usage`；最终文本以 dsh `assistant/message` 为准对账增量。审批/提问可在 Amy 线程内联回答（`POST /api/chat/amy/interactions/{interaction_id}/respond`，只允许线程属主且校验绑定会话）。取消经 `POST /api/build/sessions/{id}/cancel`。同一隐藏会话忙时 Amy 新 turn 返回 409 `busy` 并取消刚写入的排队输入（不产生脱离 Amy bridge 的幽灵 turn）；客户端在 `agent_run` 后断连会取消已启动 run。`turn_timeout_seconds`、`max_turns`（按 `step/start` 计数，超限报 `max_turns` 并收尾）与 `project_brief_chars` 均实际生效；`get_project` 的任务关联批量加载。
- **显式模式**：`mode=chat` 不创建隐藏会话、不调用 runtime，回包/turn meta 标 `agent_mode=chat_only`；`build` 模型绑定为 degraded（如 OpenCode Go 工具历史兼容性降级）**仍进入 dsh 执行**，turn meta/SSE/UI 标 `agent_model_degraded` / `model_degraded` 与原因（“模型降级”）；仅 dsh 未就绪或 build 未绑定时按 `fallback_on_unavailable` 显式 `agent_mode=degraded` + `agent_reason` 或报错，不静默退回纯文本。Amy 的 task 类消息不再被正则截成任务提案；只有显式派发入口才创建任务提案；显式“记住…”保持 Memory Core 既有行为（按 `memory_mode` 解析后即时写入并返回 `memory_change` chip，可撤销；`memory_proposal` 仅用于推测性候选/历史兼容）。
  - 证据：`tests/test_agent_policy.py`、`test_agent_context.py`、`test_agent_runtime.py`、`test_amy_agent_binding.py`、`test_amy_agent_turn.py`；`selfcheck_dsh.py` 第 3b 节验证策略禁用工具组与 bundle env 过滤；前端 `AgentActivity.test.tsx`、`AgentPolicyPanel.test.tsx`、`api/agent.test.ts`。

## 11. 后台 worker 与健康

- lifespan 中常驻循环统一注册到 `src/jobs/registry.WorkerRegistry`（bindings、usage flush、PA source poll、PA project sync、PA effect worker、memory worker、mobile push、kernel auto update、build warmer）；启动/停止带超时，单 worker 失败记录 `last_error` 不拖垮其它，状态/心跳经 `GET /api/agent/health` 暴露给管理员。
- `PaProjectJob` 的领取/重试/退避/stale 恢复走 `src/jobs/queue.py`。`PaEffect`（task_input）由 `src/pa/effects_worker.py` 消费投递，`POST /api/pa/tasks/{id}/inputs` 入队后最终进入关联会话。
- PA 结构与数据边界见 `docs/compat/PA_DATA_BOUNDARIES.md`。
