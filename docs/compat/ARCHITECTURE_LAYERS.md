# 架构分层：dsh 内核 / 接入层 / Ametrine 产品层

一句话：**dsh 是内核，Ametrine 只是它上面的一层——在接入层之上补 KB（知识库/记忆）与个人 PA 模块。**
Ametrine 不实现、不替换、也不裁剪 dsh 的原生能力；内核更新与能力开放都按这条边界处理。

> 产品本体与终局边界（个人实例 / 宪章 / 空间 / 角色 / 能力委托 / 合约协作）以 `docs/compat/PAOS_CONTRACT.md` 为准；本文件只定义 dsh 内核/接入/产品分层。

## 1. 三层与依赖方向

```
┌──────────────────────────────────────────────────────────────┐
│ 3. Ametrine 产品层                                            │
│    KB（知识库/记忆/检索）、PA（Amy、任务、工作台）、聊天、       │
│    认证/租户/权限/审计、界面                                     │
├──────────────────────────────────────────────────────────────┤
│ 2. Ametrine 接入层（只做桥接，不重造内核能力）                   │
│    src/build：runtime 进程托管、SDK JSON-RPC、模型网关、        │
│      审批/问答桥、每用户 DSH_HOME/profile 同步、控制桥          │
│    apps/dsh-bundle：out-of-tree bundle，把上下文、流事件、       │
│      KB/PA 工具与任务桥接进 dsh；不改 dsh 源码/安装目录          │
├──────────────────────────────────────────────────────────────┤
│ 1. dsh 内核层（上游依赖）                                      │
│    ~/.ametrine/dsh/runtimes/<version>                          │
│    agent loop、工具、skills、MCP、子代理/工作流、schedule/jobs、  │
│    session 持久化、权限 presets、沙箱、审批、插件管理/市场         │
│    生命周期管理：src/kernel（安装/检查/更新/回滚/自动更新）        │
└──────────────────────────────────────────────────────────────┘
       依赖方向单向：产品层 → 接入层 → 内核层
```

| 层 | 代码位置 | 只负责 | 明确不负责 |
| --- | --- | --- | --- |
| dsh 内核层 | `@deepseek-ai/dsh`（安装于 `~/.ametrine/dsh/runtimes/<version>/`）；生命周期管理在 `apps/backend/src/kernel/` | 全部 agent/build 原生能力与内核版本更新 | KB、PA、Ametrine 用户/租户业务 |
| 接入层 | `apps/backend/src/build/`、`src/agent/`、`apps/dsh-bundle/` | 进程与协议适配、模型路由网关、审批/问答桥、统一 `AgentRuntime` 外观与事件归一化、`AgentPolicy` 能力策略、`ContextAssembler` 上下文块、KB/PA 工具注入、profile 管理 | 自建沙箱/网络代理/Git 凭据库；删改 dsh preset 自带工具；复制 dsh 插件管理逻辑 |
| 策略/上下文/记忆平面 | `src/agent/policy.py`、`src/agent/context.py`、`src/personal/`、`src/pa/project_context.py` | 管理员/用户策略解析与校验、section 预算与注入 trace、Memory Core、KB scope、项目 brief | 执行工具、进程管理、任务阶段 |
| 产品层 | `apps/backend/src/pa/`（work_items/dispatch/attention/reports + service facade）、`src/jobs/`、`src/personal/`、`src/chat/`、`apps/frontend/` 等 | KB 与个人 PA 控制面（项目状态/工作项/注意力/队列/健康）、界面、账号/租户/配额/审计 | 代替 dsh 执行工具、持久化会话或管理插件 |

## 2. 边界规则

1. **内核能力只走原生入口。** 权限用 dsh 原生 `read-only` / `workspace-write` / `danger-full-access` preset；插件管理/市场、skills、MCP、schedule、subagents、workflow 等原生工具在 Build 会话里完整保留（只注入 Ametrine 技能目录与插件市场索引，`preset_overlay.py` 不再删除任何原生工具）。
2. **接入层只加不改。** 会话 overlay 只设置模型 provider、`plugin-market` 索引、原生 permission preset 与技能目录；不改 dsh 安装目录、不 fork；`apps/dsh-bundle` 只通过公开扩展点挂载。
3. **内核生命周期归内核层。** 版本指针、安装、更新自检、回滚、自动更新策略都在 `src/kernel/` 与 `~/.ametrine/dsh/kernel.json`；`build.lock` 只读取当前生效版本，不自己解析更新状态；不依赖 KB/PA/Build 业务代码。
4. **产品层只加自己的东西。** KB 与 PA 通过接入层的工具/上下文桥（`ametrine-kb`、`ametrine-pa-task`、`ametrine-project` 等）进入 Build 与 Amy，不在 dsh 里另造第二套执行、权限或会话系统；项目连续工作态（ProjectState/Log）由 PA 产品层维护，经 brief 与 runtime token 工具回注 Build，PA 任务/注意力/队列/健康是控制面。Amy 与 Build 共用 dsh 执行核（隐藏 BuildSession 绑定），能力开关由 `AgentPolicy` 政策层控制而非裁剪 preset。
5. **机制与政策分离。** dsh `standard` preset 是完整机制；`AgentPolicy` 只通过 overlay `disabled` 行 / bundle env 过滤 / dsh 原生 permission+approval 表达政策；缺行 fail-closed。上下文由 `ContextAssembler` 统一产出 section/预算/注入 trace（不含正文/密钥）；个人记忆、项目知识、会话状态分域，agent 只读/提案不直写长期记忆。
6. **队列与 worker 单一入口。** DB 作业原语在 `src/jobs/queue.py`（领约/重试/stale 恢复）；常驻循环注册到 `WorkerRegistry`；`PaEffect` 由 effect worker 消费；`GET /api/agent/health` 聚合 runtime/队列/worker 并按权限脱敏。

## 3. 内核更新（自动与手动）

- **状态与指针**：`config/dsh-lock.json` 定义仓库默认锁定版本；实际生效版本由 `~/.ametrine/dsh/kernel.json` 的 `active_version` 指针决定（缺失或失效时回落锁定版本）。
- **检查**：`GET /api/kernel/dsh` 查看当前/最新/已安装版本与最近检查结果；`POST /api/kernel/dsh/check` 从 npm registry 查询 `@deepseek-ai/dsh` 的 `latest`。
- **手动更新**：`POST /api/kernel/dsh/update`（`version` 可指定，缺省最新；需 `confirm: true`）后台执行：npm 安装到 `.install-<version>-*` 临时目录 → `dsh --version` 核对 → `scripts/selfcheck_dsh.py --runtime-dir ... --expected-version ...` 接入自检 → 通过后才移动到 `runtimes/<version>` 并切换指针；失败清理临时目录、指针不动、原因写到 `last_update`。
- **回滚**：`POST /api/kernel/dsh/rollback` 切回 `previous_version`（或指定已安装版本），不重新安装。
- **自动更新**：`PUT /api/kernel/dsh/settings` 的 `auto_update` 开关写入 `kernel.json`；开启后立即触发一次检查并在后台循环中定期检查（默认 6 小时，`AMETRINE_KERNEL_AUTO_UPDATE_INTERVAL_SECONDS` 可调）；新版本要经同一自检门禁才会切换，同一版本失败后 24 小时内不重复自动尝试。
- **切换后**：内核层通知接入层（`EngineSupervisor.invalidate_profiles()`）重新确认 profile 就绪；已运行的会话进程继续用旧二进制，新进程用新二进制。

## 4. 证据

- 后端：`pytest tests/test_kernel_update.py`（版本比较、指针回落、更新/失败清理/后台任务、回滚、自动更新退避、路由注册）、`tests/test_build_security.py::test_preset_overlay_keeps_all_native_plugins_and_enables_market`。
- 自检：`scripts/selfcheck_dsh.py` 对标准/Creator preset 都断言 `plugin_manager` / `plugin_market` 工具在内；`--runtime-dir` 可验证任意已安装版本（0.3.0-rc.2 与 0.4.0-rc.1 均实测通过）。
- 前端：设置 →「Agent 内核」面板（仅管理员可见），显示当前/最新/已安装版本、检查更新、指定版本安装切换、回滚与自动更新开关。
- PA × Build 连续工作：`tests/test_pa_project_sync.py` / `test_pa_project_fusion.py` / `test_pa_project_m4.py` 覆盖全会话 checkpoint、项目 brief、`build:project` scope、多任务工具路由、项目回顾与 Memory Core 显式提升；设计见 `docs/plans/2026-12-28-pa-build-continuous-fusion-blueprint.md`。
- 连续工作升级（项目工作台/同步与 brief 可控/主会话消息/Amy 快捷动作/自动证据/移动端项目视图/跟进 trigger）：覆盖在 `tests/test_pa_project_fusion.py`、`tests/test_mobile_api.py`、前端 `ProjectStatePanel.test.tsx`、`apps/amy-mobile/src/__tests__/projectScreen.test.tsx` 与 `dispatchSheet.test.tsx`；设计见 `docs/plans/2026-12-28-pa-build-continuous-fusion-upgrade-blueprint.md`。
