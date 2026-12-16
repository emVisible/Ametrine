# Build Daily Driver 试点与切换检查表

> 对应 Build 蓝图 M4 S4-T3。**当前状态：待主人执行真实仓库一日试点并签收**；未签收前
> Orca 仍是主力与回退入口，Build 只作为并行试点。PA 侧 1 周试点见 `docs/compat/PA_DAILY_DRIVER.md`。

## 试点前准备
- [ ] 生产服务已安装：`bash scripts/launchd_ametrine.sh install --build`，`status` 里 `/health` 200、页面 200。
- [ ] `apps/backend/.venv/bin/python scripts/doctor.py` 的 **Build 主力化**与**生产服务**段没有未解决的 FAIL
      （`build` 角色已手动绑定原生工具调用模型，非 OpenCode Go degraded；真实项目根在白名单内）。
- [ ] `apps/backend/.venv/bin/python scripts/backup_ametrine.py backup`，再 `restore` 临时库验证通过。
- [ ] 在构建页绑定一个真实仓库为项目（项目根在白名单内），确认文件树/内容/diff/git 面板可用。
- [ ] 若要 HTTPS fetch/push：在构建页保存 GitHub PAT（加密），打开项目 git 能力和对应域名 allowlist。
- [ ] 先跑一遍 `scripts/selfcheck_dsh.py`、`scripts/probe_build_sandbox.py`、`scripts/selfcheck_production.py`、`pnpm check`。
- [ ] 记下当前主力工具与回退步骤（见下文 Orca 回退规则）；Orca 保留安装、配置与历史数据。

## 一日试点记录（按实际填写）
| 日期 | 项目/仓库 | 完成的真实任务 | 涉及功能（文件/diff/commit、命令、KB/@、审批、后台任务） | 失败/阻塞与恢复 | 审批/提问数 | P0/P1 问题 |
| --- | --- | --- | --- | --- | --- | --- |
| D1 | | | | | | |

试点至少覆盖：
- [ ] 一次真实代码修改：读文件 → 改文件 → 跑测试/命令 → diff → confirm commit。
- [ ] 一次长任务或中断：排队/追加指令、取消进程树、或服务重启后显式「继续」。
- [ ] 一次审批/提问：浏览器/本机通知、刷新后 pending 仍可回答、超时配置生效。
- [ ] 一次知识/上下文使用：`@` 引用 KB/产物，或 `/compact` `/plan` `/goal` 与上下文用量显示。
- [ ] 一次失败或阻塞记录：错误信息可解释、能按提示恢复，无静默挂起。

## 指标（从页面/事件/审批记录统计）
- 完成任务数 / 失败原因分布（模型、工具、审批超时、沙箱/网络、dsh runtime）
- 中断/重启恢复次数与成功率（显式继续后同一 dsh 会话续跑）
- 审批/提问响应时间与超时次数
- 后台任务与空闲回收是否互踩；取消后是否残留进程/端口
- 越权/沙箱拒绝是否符合预期（项目外路径、`.env`、`~/.ssh`、未授权域名/私网被拒）
- 备份/恢复演练耗时与结果
- P0（阻塞主力使用：丢数据、无法启动、越权、不可恢复卡死）/ P1（明显退化但有 workaround）数量

## P0 定义与修复
- P0 示例：服务起不来或 `/health` 长期非 200；项目文件/会话数据丢失或损坏；沙箱越权/凭据泄漏；
  审批/取消后进程不可控；恢复脚本校验失败且无法恢复。
- 每个 P0 必须有：现象、复现步骤、修复提交、回归测试/验证记录；未解决 P0 不得切主。
- 修复后重跑相关测试与 `doctor.py`，必要时更新本表与 `docs/compat/OPERATIONS.md`。

## 切主检查表（全部勾选且主人书面确认后才把 Build 设为主力）
- [ ] 一日试点记录完整，无未解决 P0。
- [ ] `doctor.py` 的 Build/生产/PA 段无未解决 FAIL；`/health` 200；生产页面可打开并完成一次 Build turn。
- [ ] 最新备份 `verify` + `restore` 通过；备份目录/口令存放方式已确认。
- [ ] Orca 回退/切回演练通过（见下）并已记录日期、步骤、结果。
- [ ] 主人签收：切主日期 = 待填；确认人 = 待填（未签收前不切默认主力）。

## 切主与 Orca 回退/切回规则
### 切主
- 保持生产服务运行在 `http://127.0.0.1:3000/`（或主人指定端口），日常任务从 Build 发起；
  personal 模式入口按 PA 蓝图用 `/isla`，构建工作台在 `/build/workbench`。
- 保留 Orca 安装、配置与历史数据，不在切主时卸载或清理；保留最近 7 份备份。

### 回退触发条件（任一即可，不必等确认）
- 任何未解决的 P0（数据丢失/损坏、越权/凭据风险、服务无法恢复、审批/取消失控）。
- Build 生产服务持续不可用且短时间无法修复（先用 `restart`/日志定位；修不好就回 Orca）。
- 模型 provider 长时间不可用且没有可接受 fallback，导致当天主要任务无法推进。
- 主人主观判断当天 Build 不可靠。

### 回退步骤（Orca 回退期）
1. 立即把当天主力任务切回 Orca；保留 Build 现场（会话、项目文件、审批、日志），不要删数据。
2. 如服务异常：`bash scripts/launchd_ametrine.sh logs` 保存日志，记录 `/health` 与错误；
   不要边查边继续派破坏性任务。
3. 需要停 Build 生产服务时：`bash scripts/launchd_ametrine.sh uninstall`；如需回开发模式再 `./dev.sh`。
4. 在 Orca 里打开同一真实仓库继续当天任务（路径与项目根一致，避免两边同时改同一文件）。
5. 如遇数据损坏风险：按 `docs/compat/OPERATIONS.md` §4.2 用最新备份恢复，再验证行数/迁移版本。
6. 在 `docs/compat/DAILY_DRIVER.md`（或主人指定的试点记录）记下：回退时间、原因、影响范围、保留的现场/备份。

### 回退演练（切主前必须做一次）
- [ ] 选一条旧 Build 会话/任务，确认不依赖 PA 任务表也能在 Build 页查看历史；同时确认 Orca 能打开同一仓库并完成一次只读或小改动。
- [ ] 模拟生产服务不可用：`launchd_ametrine.sh restart` 或停掉服务后，按上面回退步骤记录日志并确认 Orca 可接管。
- [ ] 演练后用 `scripts/backup_ametrine.py restore` 验证最新备份仍可恢复；把结果填到下面。
- 演练日期/结果：待填

### 切回 Build
- 解决触发回退的问题并留下验证证据（测试、`doctor.py`、`/health`、一条真实 Build turn 冒烟）。
- 再跑一次备份 `verify`/`restore`；主人确认后再切回 Build，并在本表记录切回日期与确认人。

## 签收
- 试点日期/仓库：待填
- 未解决 P0：待填（目标 0）
- Orca 回退演练：待填
- 主人签收 / 切主日期：待填（未签收前 Orca 仍为主力）
