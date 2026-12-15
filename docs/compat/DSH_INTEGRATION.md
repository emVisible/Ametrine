# DSH 集成契约（Phase 0 实测版）

状态：**已验证**，2026-12-15。
锁定版本：`@deepseek-ai/dsh@0.3.0-rc.2`（`config/dsh-lock.json`）。
自检入口：`apps/backend/.venv/bin/python scripts/selfcheck_dsh.py`（不需要真模型、不碰真实 `DSH_HOME`）。

这里是 Ametrine Build 与 DeepSeek Harness（dsh）之间的**契约**，不是设计愿景。
每条结论都有对应的自检项；升级 dsh 前先跑自检，任何一条变了都先改这里再改代码。

## 1. 依赖边界

dsh 是上游依赖，**不是 vendor、不是 fork**：

- 运行时安装到 `~/.ametrine/dsh/runtimes/<version>/`，版本由 `config/dsh-lock.json` 锁定。
- `DSH_HOME` 固定为 `~/.ametrine/dsh/home`，与个人日常 `~/.dsh` 完全隔离。
- 不修改安装目录里的 dsh 源码；Ametrine 的能力全部通过 **out-of-tree dsh bundle** 注入。
- 升级只有一条路：换锁文件版本 → 安装新运行时到新目录 → 跑 `scripts/selfcheck_dsh.py` → 切换指针；
  失败就指回旧目录。禁止在旧运行时目录上原地打补丁。

## 2. 运行时与配置

| 项 | 值 |
|---|---|
| 运行时 | `~/.ametrine/dsh/runtimes/0.3.0-rc.2/node_modules/.bin/dsh` |
| `DSH_HOME` | `~/.ametrine/dsh/home` |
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
approval/request      (server -> client 请求) {sessionId, toolName, ...}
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
- 不使用 `OpenAICompatBackend.chat` 作为网关转发器：它只保留少量生成参数，会丢掉 `tools`。
  网关自己构造上游请求，但复用 `providers`/`crypto`/`usage` 的连接与记账逻辑。
- **OpenCode Go 的 Chat Completions 不能回放 assistant.tool_calls**（实测 0.3.0-rc.2 +
  `subq-savant-1.4-free`）：一旦历史里出现原生工具调用，下一次请求会被上游以
  `input/N/output: must be string` 拒绝，带不带 tool 结果都一样；`reasoning_details`
  也会因缺少 provider_metadata 被拒。网关对 OpenCode Go **有损降级**：把历史里的
  工具调用/结果改写为普通文字（`[tool call …]` / `[tool result …]`），并去掉
  `reasoning_details`。当前轮的 native tool 调用仍然有效，后续轮次按文字继续。
  这是上游限制的绕行，不是协议保证；升级后要重跑自检并复测 Creator 的审批流。

## 5. Out-of-tree bundle

Ametrine 的 dsh 能力是一个标准 bundle：`apps/dsh-bundle`（包名 `@ametrine/dsh-bundle`），
manifest 使用 `dsh.bundle.patch`，只通过 profile 安装，不写进 dsh 安装目录。

行（rows）：

| 行 id | 作用 |
|---|---|
| `ametrine-context` | 注册 `ametrine_context` 工具，向 Ametrine 后端读取个人 brief / 今日活动 |
| `ametrine-control` | 回环控制桥：把 `pluginManager` / `pluginMarket` 暴露给 Ametrine 后端（仅 127.0.0.1 + 每进程 token） |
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
- 插件管理是**全局 profile** 操作。Ametrine 只允许管理员通过 Plugin Studio 修改正式 profile；
  Creator 会话只能改自己的 dev profile（进程内 `plugin_manager` 工具，仍需 SDK 审批）。

## 6. 会话生命周期（Ametrine 侧）

- 每个活跃 Build 会话一个 dsh runtime 进程（`EngineSupervisor`）。这样取消一个会话不会影响其他会话。
- 进程启动 → `initialize` → 如果会话已存在则 `session/resume` → `session/prompt`。
- `session.event` 归一化后写 `build_event`；`assistant/message` 同时更新会话最后回复。
- `ametrine-stream` 把 token 级 `text-delta` / `reasoning-delta` 每 80ms 批量 POST 到后端内存缓冲；
  前端每 250ms 读取 `/api/build/sessions/{id}/live`。最终以 `assistant/message` 事件为准，
  增量缓冲在段结束、取消、失败和启动新 turn 时清空。重启不会留下半截正文。
- `approval/request` / `user-question/ask` 落 `build_interaction` 并暂停等待用户；用户回答通过 API 回传。
- 取消：杀进程、标记 run `cancelled`、保留已产生的部分事件；下次提示自动 resume。
- 进程退出/崩溃：保留会话与事件，状态置 `failed`，下一次提示重新启动并 resume。
- 构建产物：每轮结束后扫描 workspace 中新增/修改的文件，登记 `artifact`；不把文件内容塞进 DB。

## 7. 已知限制（0.3.0-rc.2）

1. 无 cancel RPC；只有进程级取消。
2. 无协议版本协商；只能靠锁版本 + 自检。
3. `--dump-config-schema` 对合成树的 `insert:` 行报错（stdout 可用）。
4. 一个进程一个默认 preset；Creator 与 Build 必须分进程。
5. 插件 UI（`client.js` slots）不在 Ametrine Shell 内渲染；V1 只接引擎插件，不接 dsh Web 的 UI 插件。
6. 插件市场需要显式配置索引；默认没有索引，不训练模型去猜。
7. `pluginManager` 修改的是 profile 全局状态，不存在“按用户隔离”的插件安装。
8. OpenCode Go 的原生工具调用历史无法回放（见 §4），网关做了有损文字降级。
9. Ametrine Build 页面的 token 级增量走内存轮询（250ms），最终消息仍来自 step 级
   `session.event`；断线/刷新时只显示已完成的消息。
10. 控制桥每次操作会启动一个真实 dsh runtime；`pluginManager` 的 HMR 应用结果
    与 `application: restart-required` 都以 dsh 返回值为准，Ametrine 不重新解释。
11. 后端重启后，没有活 runtime 的 `running/waiting` 会话会在启动时收尾为失败并附原因；
    前端不会再永久停在「运行中」。
12. Build 的 gateway token、runtime 进程表、审批 Future 与 token 级增量都在后端进程内存里。
    多 worker 部署时必须让同一 Build 会话粘到同一个 worker（或后续换成共享 token/队列）；
    当前默认的单 worker 本地部署不受影响。

## 8. 升级流程

1. 改 `config/dsh-lock.json` 的 `version` 与 `runtime.dir`（新目录）。
2. 安装：`apps/backend/.venv/bin/python scripts/install_dsh.py`（读锁文件，幂等；换版本时先改 `runtime.root` 或直接改版本）。
3. 跑 `scripts/selfcheck_dsh.py`；任何一项失败就停，不改指针。
4. 通过后重启后端；`/api/build/status` 应报告新版本与 `ready`。
5. 保留旧运行时目录至少一个版本，回滚 = 改锁文件 + 重启。

## 9. 安全边界

- Build runtime 的 workspace 在 `~/.ametrine/build/workspaces/<id>`，不指向用户主目录。
- 网关 token 与控制桥 token 都是每进程随机值，不落库、不进日志。
- 控制桥只绑 127.0.0.1；Ametrine API 侧再做一次管理员/所有权校验。
- dsh 子进程不继承 Ametrine 的数据库口令、加密主密钥与 Provider API Key；
  `sanitized_env()` 会剔除 `PROVIDER_KEY_ENCRYPTION_KEY`、`POSTGRE*`、`*_API_KEY` 等。
- 插件安装可执行构建脚本，属于高风险动作：Plugin Studio 必须二次确认，并保留 profile 快照与审计。
- 远端模式下 Provider 密钥只在 Ametrine 进程内解密；dsh 永远只看到本地网关地址和短期 token。
