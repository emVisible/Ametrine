# Ametrine 生产服务、备份恢复与升级手册

> 对应 Build 蓝图 M4（S4-T1 / S4-T2）。开发仍用 `./dev.sh`；生产由 macOS launchd 启动
> `scripts/production_runner.py`（无 `--reload`、应用内单 worker 锁、托管前端构建产物、
> 轮转日志）。生产与开发共用同一把单 worker 锁，不能同时运行。

## 1. 生产服务（launchd）

```bash
# 首次或每次前端/后端改动后（会先 pnpm build，再写 LaunchAgent 并启动）
bash scripts/launchd_ametrine.sh install --build

# 查看 launchd 状态、/health 与生产页面
bash scripts/launchd_ametrine.sh status

# 优雅重启（launchctl kickstart -k，SIGTERM 走 uvicorn/lifespan 收尾）
bash scripts/launchd_ametrine.sh restart

# 跟随轮转日志
bash scripts/launchd_ametrine.sh logs

# 卸载（保留日志与备份）
bash scripts/launchd_ametrine.sh uninstall
```

- 安装位置：`~/Library/LaunchAgents/com.ametrine.backend.plist`（可用 `AMETRINE_LAUNCHD_LABEL` 改 label）。
- 地址：`http://127.0.0.1:3000/`（页面与 `/api`、`/health` 同源；端口可用 `--port` 或 `AMETRINE_BACKEND_PORT` 改，
  plist 会同步设置 `AMETRINE_BUILD_GATEWAY_BASE`，dsh 内部回调跟着端口走）。
- `plist` 属性：`RunAtLoad` + `KeepAlive`（进程退出/重启机器后自动拉起），`ThrottleInterval=5`，
  参数固定不带 `--reload` / `--workers`；幂等保护在 `apps/backend/src/production.py`，重复启动会报持有锁的 pid。
- 托管前端：生产进程设置 `AMETRINE_ENV=production` / `AMETRINE_SERVE_FRONTEND=1`，直接托管
  `apps/frontend/dist`（SPA 深链接回退 `index.html`；`/assets/*` 带哈希缓存，`index.html` 不缓存；
  缺失资源返回 404，未知 `/api/*` 不被页面吞掉）。
- 日志：`~/Library/Logs/Ametrine/backend.log`，由运行器按 10MB 轮转保留 5 份（可用
  `AMETRINE_LOG_MAX_BYTES` / `AMETRINE_LOG_BACKUPS` 调整）；目录 0700、文件 0600。
- `/health` 带短超时探测各依赖（Postgres 2s、Redis/ Milvus 1s），依赖未起时快速返回
  HTTP 200 + `"status":"degraded"`，不再因 Milvus 连接阻塞导致探针超时。
- 想回到开发模式：先 `bash scripts/launchd_ametrine.sh uninstall`（或停掉 launchd 进程），再 `./dev.sh`。

### 生产自检（不改现有库/项目）

```bash
apps/backend/.venv/bin/python scripts/selfcheck_production.py
```

在隔离临时库、临时 smoker 用户（id 99999）和假原生 OpenAI 兼容 provider 上启动
`production_runner.py`，验证 `/health` 200、生产页面 200、登录/项目/模型绑定，并通过真实
Build runtime 完成一次 turn（回复取自假 provider）。需要 PostgreSQL、锁定 dsh runtime、
macOS Seatbelt 与已构建的 `apps/frontend/dist`；结束自动删临时库、临时目录与 smoker 的
build/dsh home/本次 session overlay，不碰现有数据库和项目。

## 2. 部署体检（doctor）

```bash
apps/backend/.venv/bin/python scripts/doctor.py          # 快
apps/backend/.venv/bin/python scripts/doctor.py --live   # 再真打一次推理
apps/backend/.venv/bin/python scripts/doctor.py --json -v
```

退出码 0 = 无 FAIL（WARN 不拦部署）。M4 新增/修正的检查：

- `alembic_version` 与迁移脚本当前 head 比对（不再硬编码旧 revision）。
- **Build 主力化**：`build` 角色已绑定原生工具调用模型、不是 OpenCode Go degraded、`native_tools=true`；
  项目根白名单可读、已绑定项目根目录存在且位于白名单内；代理未开启测试用环回放行；
  Git 凭据加密密钥可用，并提示是否已保存 GitHub PAT。
- **生产服务**：launchd plist 是否存在且由 `production_runner.py` 启动、无 `--reload`/`--workers`、
  已设置 production/静态前端环境、`KeepAlive`+`RunAtLoad`、前端 `dist/index.html`、
  本机 `/health` 200 与生产页面可打开。
- **PA 控制面**：`build` 角色绑定、PA 任务表、effect outbox 死信。

若 `build 角色绑定原生模型` 报 FAIL：到管理台「模型推理」页手动绑定 `build` 角色（不会自动回退 `llm`；
OpenCode Go 只作为显式 degraded 备选），再跑一次 `doctor.py`。

## 3. 备份

```bash
# 默认写到 ~/.ametrine/backups/ametrine-backup-<UTC时间>/；--out 可改根目录
apps/backend/.venv/bin/python scripts/backup_ametrine.py backup --keep 7
```

备份目录权限 0700，包含：

- `database.dump`：`pg_dump -Fc --no-owner --no-privileges` 的完整 PostgreSQL dump（含 `alembic_version`）。
- `manifest.json`：UTC 时间、应用版本、`alembic_version`、全部 public 表名与逐表行数、
  `build_workspace` 清单（root_path/存在性/git 仓库标记/能力摘要）、`documents` 原文清单
  （document_id/title/stored_path/缺失标记/备份路径/大小/sha256）、配置副本 sha256、dump sha256、
  dsh 锁版本、前端产物是否就绪。
- `files/documents/`：`document` 表引用的 `DOC_ADDR` 原文副本（逐文件 sha256 记录在 manifest；
  原文已丢失的历史文档标记 `missing: true`，不伪造文件）。
- `config/backend.env`、`config/frontend.env`、`config/dsh-lock.json`：关键配置副本（0600，含密钥）。
  不要把备份目录提交或公开分享。

脚本不会打印 `.env` 内容或数据库口令。

## 4. 恢复演练与真实恢复

### 4.1 恢复验证（只读安全检查，不碰正在用的库）

```bash
apps/backend/.venv/bin/python scripts/backup_ametrine.py verify <BACKUP_DIR>
apps/backend/.venv/bin/python scripts/backup_ametrine.py restore <BACKUP_DIR>
```

`restore` 会新建一个临时库（`ametrine_restore_<时间>_<随机>`），`pg_restore --exit-on-error` 还原，
再逐项比对：`alembic_version`、表集合、每张表行数；同时把 `manifest.documents` 中的原文备份校验并复制到临时目录，
任一 sha256 不一致即失败。校验通过/失败后都会 `DROP DATABASE ... WITH (FORCE)`
（`--keep` 可保留临时库排查）。`--files-to <DIR>` 可把校验后的原文副本落到指定目录（例如恢复前预检或准备
重新放回 `DOC_ADDR`）。任一 sha256/版本/行数/原文不一致返回非 0。

### 4.2 真实恢复（灾难恢复时由主人执行）

1. 停掉服务：`bash scripts/launchd_ametrine.sh uninstall`（或停掉 dev 窗口），确认没有后端进程在跑。
2. 确认要恢复的备份目录已通过 `verify`，并另存一份当前库备份（如有必要）。
3. 把配置副本放回（如果要恢复旧配置）：
   `cp <BACKUP_DIR>/config/backend.env apps/backend/.env`（0600；frontend 同理），
   `config/dsh-lock.json` 按需对照，不要盲目覆盖更新的 dsh 锁。
4. 恢复原文与数据库（口令只放 `PGPASSWORD` 环境变量，不要写进命令行）：
   - 先把备份原文恢复到独立目录并校验：`scripts/backup_ametrine.py restore <BACKUP_DIR> --files-to <临时目录>`
     （确认输出原文计数与 `OK`），核对后再把 `files/documents/` 中文件放回 `DOC_ADDR`（文件名保持
     `manifest.documents[].source_name` 或 `stored_path` 指向的名字；若原 `stored_path` 为旧绝对路径，
     按文件名放到 `DOC_ADDR` 下即可被解析）。
   - 重建数据库并还原：
   ```bash
   # 从 apps/backend/.env 的 POSTGRE_ADDR 取 host/port/user/database；需要账号有 CREATEDB
   dropdb --if-exists <dbname> && createdb <dbname>
   PGPASSWORD='<口令>' pg_restore --no-owner --no-privileges --exit-on-error \
     --host <host> --port <port> --username <user> --dbname <dbname> \
     <BACKUP_DIR>/database.dump
   ```
   （或 `createdb <新库名>` 后把 `.env` 的 `POSTGRE_ADDR` 指过去，确认备份由脚本 `restore` 验证通过。）
5. 启动生产服务：`bash scripts/launchd_ametrine.sh restart`（或 `./dev.sh`），确认
   `curl -fsS http://127.0.0.1:3000/health` 返回 200；`bash scripts/launchd_ametrine.sh status`。
6. 跑 `apps/backend/.venv/bin/python scripts/doctor.py --live`，核对 `alembic_version` 与项目/工作区清单。
7. 在 Build 页打开一个历史会话，确认消息与项目文件仍在；记录恢复时间与备份目录。

## 5. 升级

1. **先备份**：`apps/backend/.venv/bin/python scripts/backup_ametrine.py backup --keep 7`，
   并跑一次 `restore` 验证备份可用。
2. 更新代码/依赖（`git checkout`/`uv sync`/`pnpm install`，按项目正常流程）。
3. 数据库迁移：`cd apps/backend && .venv/bin/alembic upgrade head`（当前 head 由迁移脚本单一来源决定；
   不要在空库直接 `alembic upgrade head`，空库用 `scripts/init_db.py --create-database`）。
4. 前端重新构建：`cd apps/frontend && pnpm check && pnpm build`。
5. 重启：`bash scripts/launchd_ametrine.sh restart`；确认 `/health` 200、生产页面可打开、日志无异常。
6. 体检：`apps/backend/.venv/bin/python scripts/doctor.py --live`，FAIL 逐条修复后再算升级完成。
7. dsh 内核升级走管理员界面「设置 → Agent 内核」或 `/api/kernel/dsh`（自动/手动更新、回滚），
   或 CLI 改 `config/dsh-lock.json` → `scripts/install_dsh.py` → `scripts/selfcheck_dsh.py`；
   两种路径都以自检通过为切换指针前提，细节见 `docs/compat/DSH_INTEGRATION.md` 与
   `docs/compat/ARCHITECTURE_LAYERS.md`。

### 回滚

- 代码：切回上一版 tag/commit，重新 `uv sync` / `pnpm build` / 重启服务。
- 数据库迁移：优先用备份恢复（§4.2）而不是手写 down migration；若只是代码回滚且迁移兼容，先用
  `alembic current` 确认当前版本与旧代码匹配，不匹配就走备份恢复。RAG 治理新增的
  `b0c1d2e3f4a5` / `c1d2e3f4a5b6` / `d2e3f4a5b6c7` 为增量列/表/唯一 active 索引，迁移脚本均提供 downgrade；
  Milvus v2 重建与回滚见 `docs/compat/RAG_GOVERNANCE.md` §6。
- dsh：`POST /api/kernel/dsh/rollback`（或界面「回滚」）切回上一已安装版本并确认自检状态。
- 任何回滚后都跑 `doctor.py` 与一条真实 Build 会话冒烟，确认审批/会话/项目数据正常。

## 6. 剩余闭环：A2A 出站、离线评测自检与移动同步

### 6.1 公网 A2A 出站开关（默认关闭）

- 配置 `apps/backend/.env` 的 `AMETRINE_A2A_OUTBOUND_ALLOWED_HOSTS=<host1>,<host2>`（只写主机名，不含协议/端口；留空 = 出站完全关闭，接口返回 403）。
- 仅允许 HTTPS 默认端口 443；目标卡与 endpoint 必须都在白名单；解析到私网/回环/链路本地等非公网地址一律拒绝；不跟随重定向；卡片 ≤64KB、RPC 响应 ≤128KB、超时 10s/15s。
- 登记分两步：先 `preview` 拿到 `card_sha256`，再由主人显式 `register` 提交 `expected_card_sha256` 固定指纹；目标卡片变化后 `check` 会标 `changed` 并阻断发送，需重新预览+确认。
- 改配置后重启后端（`./dev.sh restart backend`）；出站响应仅作不可信展示，不自动写入记忆/任务。

### 6.2 离线评测自检（CI 与本地一致）

```bash
cd apps/backend
.venv/bin/python ../../scripts/rag_eval.py --self-test
.venv/bin/python ../../scripts/paos_value_eval.py --self-test
.venv/bin/python ../../scripts/amy_quality_eval.py --self-test
.venv/bin/python ../../scripts/amy_quality_llm_judge.py --self-test
.venv/bin/python ../../scripts/amy_quality_human_eval.py --self-test
```

- 五条自检均为离线确定性检查（不连模型/不写业务库），已接入 `.github/workflows/checks.yml` 的 backend job；失败会直接红灯，但不代表真实模型/DB/人评评测。
- 真实评测仍需手动：
  - 价值评测 `apps/backend/.venv/bin/python scripts/paos_value_eval.py --json-out ...`（需 PostgreSQL，隔离临时 schema 自动清理）。
  - Amy 真实模型回答质量 `apps/backend/.venv/bin/python scripts/amy_quality_eval.py --json-out ...`（需当前绑定 llm，不写聊天/记忆表）。
  - Amy LLM 裁判 `apps/backend/.venv/bin/python scripts/amy_quality_llm_judge.py --answers docs/compat/amy_quality_eval_baseline.json --json-out docs/compat/amy_quality_llm_judge_baseline.json`（当前裁判与回答同为绑定 llm，报告含 `same_model_as_answers` 限制标记；输出非法 JSON 会重试一次，仍失败计 `judge_error`）。
  - 人评基线：`scripts/amy_quality_human_eval.py --template-out docs/compat/amy_quality_human_review_template.json` 生成模板（已提交空模板，未伪造分数）；真人填写 `verdict(pass/fail)/score(1..5)/note` 后 `--ratings <file> --json-out <report>` 聚合多数决、一致率与阈值门。

### 6.3 移动端个人记忆增量同步

- 后端路由：JWT `GET /api/personal/memory/sync?cursor=&limit=`，设备令牌 `GET /api/mobile/memory/sync?cursor=&limit=`；游标形如 `v1:<seq>:<hash16>`，账本重链/旧游标返回 `full=true + resync_required=true`。
- `amy-mobile` 在记忆页前台每 10s 用持久化游标调用移动端同步端点，有变更/删除或 `resync_required` 时失效并重取记忆查询；退出配对/登出清理游标；非前台不轮询，不宣称 E2EE。

### 6.4 A2A 入站提醒

- 新公开请求同一事务写入 `pa_notification`（`kind=a2a_request`，`dedupe_key=a2a-request:{id}`，payload 仅 `request_id/public_id`，标题/正文通用不含请求内容/署名），复用现有 outbox 与移动 push 投递；主人接受/拒绝/转任务后 pending 通知自动置 `withdrawn`。`GET /api/pa/notifications` 可查看与撤回。

### 6.5 E2EE 记忆保险库（路线 A：服务端盲存）

- 迁移：`d4e5f6a7b8c9_e2ee_memory_vault.py`（新增 `e2ee_device_key` / `e2ee_key_wrap` / `e2ee_memory_item` 与序列 `e2ee_memory_item_seq`）。
- 客户端入口：Amy → 系统 → 记忆 →「端到端加密记忆保险库」。
  - 首台设备点「启用 E2EE 保险库」：浏览器 Web Crypto 生成 ECDH-P256 设备密钥与 AES-256 保险库密钥，向服务端登记设备公钥并上传设备密钥包裹；显示恢复密钥（只显示在本机，请离线保存）。
  - 新设备点「加入已有保险库」登记新设备公钥后，输入恢复密钥解锁，并把保险库密钥包裹给所有缺少包裹的活跃设备；已有设备下次出现后可用本机私钥自动解包。
  - 已解锁面板「迁移旧明文记忆」列出当前活跃明文记忆：点击「加密迁移」→ 再点「确认迁移并擦除明文」会把条目加密写入保险库（`mig-<source_id>`），然后调用 `POST /api/personal/e2ee/memory/migrate` 擦除服务端 `personal_memory_item`、重写个人账本哈希链并清理任务/输入/BuildEvent/审计明文副本；不生成服务端可解密的离线备份，历史离线备份不保证被擦除，操作不可恢复。
  - 保险库条目在浏览器本地加密后上传（`PUT /api/personal/e2ee/memory/items/{item_id}`），同步只拉密文/墓碑（`GET /api/personal/e2ee/memory/sync`），服务端不解析也不保存明文；删除写墓碑。
- Amy 对话：已解锁设备每次请求会在请求体内临时附带最多 12 条解密记忆（`e2ee_memory`），服务端只把它们作为本轮 `<memory_evidence>` 注入 prompt，不写消息表/meta/记忆/审计正文；模型推理过程仍需服务端在本轮临时处理明文（推理运行期日志层不在密码学保证内）。
- 安全边界：设备私钥保存在当前浏览器 localStorage，XSS 可读取，因此必须配合前端安全与 CSP；服务端只能存公钥/包裹密文/密文条目，无服务端密钥恢复；撤销设备会删除该设备在服务端的全部密钥包裹；撤销后用面板「轮换密钥并重新加密」生成新保险库密钥、为所有活跃设备上传新版本包裹（version+1）并逐条重加密条目，成功后清理旧版本包裹（失败时尽力回滚已更新的条目并删除新包裹；回滚为 best-effort，极端中断需人工重试/排查）。现有服务端明文个人记忆尚未迁移到 E2EE，两者并存；移动端原生界面尚未接入该保险库。

### 6.6 ShareContract e2ee_space 客户端加解密

- 适用：跨租户共享合同 `resource_type=database`、`mode=e2ee_space`（只读数据库密文合同；可信模式仍由服务端解包密钥）。
- 提供方创建：在共享合同面板选择 e2ee_space，输入约定的「共享口令」与明文，点击「本地加密并填充包裹密钥」→ 浏览器用 PBKDF2-SHA256(210000) 派生 KEK、随机 256-bit 共享密钥包裹为 `wrapped_key`，并用共享密钥 AES-256-GCM 加密明文为 `ciphertext`；点击创建后合同建立并自动上传密文。口令需通过其他渠道告知接收方，服务端不接触口令/明文。
- 接收方查看：接受合同并在合同行签发短时能力令牌后，在合同面板输入共享口令点击「获取并本地解密」→ 调用 `/api/share/access/contracts/{id}/key` 与 `/content` 取回不透明 `wrapped_key`/`ciphertext`，在浏览器本地解包并解密展示（仅在内存，不写服务端）。
- 安全边界：服务端只存不透明包裹与密文（无法解密/检索/索引/写入）；错误口令或篡改密文在客户端校验失败；轮换密钥可使用同一口令重新加密新内容，或客户端 `rewrapShareKey(old→new)` 生成新包裹上传；无服务端密钥恢复；历史密文版本不保留（合同只保留最新密文与哈希）。
