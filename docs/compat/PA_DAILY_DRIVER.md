# PA Daily Driver 试点与切换检查表

> 对应 PA 深度升级蓝图 M5 S5-T5；1 周真实使用（编码/审阅/知识/主动候选）由主人执行并签收。未签收前 Orca 仍是回退主力。

## 试点前准备
- [ ] `cd apps/backend && .venv/bin/alembic upgrade head` 到最新 head；确认现有 Build 会话/账本数据仍在。
- [ ] 管理台「模型推理」手动绑定 `build` 角色；确认不是静默回退到 `llm`。
- [ ] 启动 Isla（`/isla`）与 Build 工作台（`/build/workbench`）；确认 personal 模式默认入口为 Isla。
- [ ] 配置至少一个本地文件/定时主动 Source；先以 `accept_mode=observe` 运行一周观察。
- [ ] 跑一遍 `pnpm check` / `pnpm build`、`scripts/selfcheck_dsh.py`、`scripts/probe_build_sandbox.py`、`scripts/doctor.py`。
- [ ] 确认备份可用（M4 生产化未完成前先手工备份 Postgres 与项目目录）。

## 1 周真实使用记录（每天一行）
| 日期 | 编码任务 | 审阅/知识任务 | 并行/打断/恢复 | 审批/提问 | 主动候选 | P0/P1 问题 |
| --- | --- | --- | --- | --- | --- | --- |
| D1 | | | | | observe: 本来会派什么 | |
| D2 | | | | | | |
| D3 | | | | | | |
| D4 | | | | | | |
| D5 | | | | | | |
| D6 | | | | | | |
| D7 | | | | | | |

## 指标
- 派单成功率 / 失败原因分布
- 中断恢复成功率（重启后显式继续）
- 待你处理响应时间（Isla 收件箱 / Build 工作台同源）
- 证据完整度（报告 summary + artifacts/diff/tests/usage）
- 主动候选 observe 准确率（would_create 是否值得派）
- 误派 / 重复派发 / 越权 / 记忆越界次数（目标 0）

## 记忆与上下文边界自检
- [ ] Build 任务未显式引用时，模型请求不含个人 brief/账本/全量 KB。
- [ ] Build 不直接写 `personal_ledger`；只有 Isla 在用户确认后按记忆门写入并审计。
- [ ] 任务报告只写 TaskReport/evidence/activity；个人原文不进入导出 JSONL。

## 数据保留与清理
- 默认保留策略：任务引用/摘要/hash 90 天（可配）；导出仅含脱敏摘要，不含密钥/个人原文。
- 按任务删除：`DELETE /api/pa/tasks/{id}/data` 后不可再导出且审计留痕；清理前确认证据不再需要。

## 切主与 Orca 回退
- [ ] 试点无未解决 P0，主人按本检查表签收。
- 切主：personal 模式默认入口保持 `/isla`；Build 页保留旧会话入口与管理员 Plugin Studio。
- 回退：保持 Orca 为回退主力；停用 `/isla` 入口与 PA 主动 Source（`pa_source.status` 可暂停/删除），继续用 `/build` 旧构建会话；不删除 `personal_ledger` 与历史 Build 数据。
- 回退演练：用一条旧 Build 会话完成一次对话/构建，确认不依赖 PA 任务表；记录演练结果。
- 数据保留说明：回退后 PA 表保留只读/可导出；确认不再需要后按任务/保留期清理。

## 签收
- 试点结论：待填
- 未解决 P0：待填
- 主人签收：待填（未签收前不切默认）
