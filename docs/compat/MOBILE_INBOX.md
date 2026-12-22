# Mobile Inbox PWA 接入与排障

Ametrine 的移动端首版是 **收件箱优先的 PWA**（`/m`）：手机不保存账号密码或管理员 JWT，只凭桌面配对得到、可逐台撤销的设备令牌访问受限 `/api/mobile/*`；Web Push 只做叫醒，通知不携带任务标题、正文或摘要。

## 1. 边界（先读）

- 只做 PA 注意力/任务收件箱与任务控制（当前阶段允许的动作）；**不做**知识库、设置、推理管理、文件树/终端/diff、独立 Build 会话交互。
- 手机必须通过 **HTTPS 同源**访问（Service Worker / Web Push 要求安全上下文）；推荐用 Tailscale Serve，仅 tailnet 内可达。**不要**把后端绑到 `0.0.0.0` 或暴露公网。
- 主机（Mac）睡眠/合盖/离线时手机连不上，任何方案都一样。
- iOS 需 16.4+ 且把 PWA「添加到主屏幕」后才有 Web Push；后台/锁屏送达可靠性弱于原生 APNs。
- 已送达的系统通知无法撤回；注意力回答/撤回后停止后续投递，打开应用刷新可见最新状态。

## 2. 让手机可达（Tailscale Serve，同源 HTTPS）

首选：让后端单进程托管构建好的前端，再把本机 3000 端口交给 Tailscale 私有 HTTPS：

```bash
cd apps/frontend && pnpm build
# 启动后端时带上（launchd 生产运行器同样设置 AMETRINE_SERVE_FRONTEND=1）
AMETRINE_SERVE_FRONTEND=1 uvicorn ... --host 127.0.0.1 --port 3000
# 仅暴露给同一 tailnet，不开公网 Funnel
tailscale serve --bg 3000
tailscale serve status
```

`tailscale serve status` 会给出 `https://<machine>.<tailnet>.ts.net`；把它的基址写进 `.env` 的 `MOBILE_PUBLIC_URL`（不要带尾部斜杠）。手机安装 Tailscale 并加入同一 tailnet 后，在手机浏览器打开该地址（或直接打开 `https://…/m/pair`）。首次启用 Serve 若 CLI 提示 “Serve is not enabled on your tailnet”，在浏览器打开它给出的管理台链接启用 Serve 即可；**不要勾选可选的 Tailscale Funnel**（那是公网暴露，收件箱只需要 tailnet 私有访问）。

如果当前由 Arborist / `arborist-start.sh` 以开发形态运行（Vite :8000 + uvicorn `127.0.0.1:3000`）：Vite 已配置 `/api` 代理并允许 `.ts.net` Host（`vite.config.ts` 的 `allowedHosts`），可直接 `tailscale serve --bg 8000` 同源访问；配对、收件箱、manifest 与 Service Worker 都可用。注意该入口依赖 Vite 开发服务（无生产缓存、HMR 在 tailnet 域名下可能重连失败但不影响页面与 PWA），长期使用建议回到上面的单进程生产模式。不要用手机直接打开 `http://127.0.0.1:8000`，那是手机自己的 localhost。

## 3. 配置 Web Push（可选）

不配置也能用配对与收件箱（4 秒轮询）；`GET /api/mobile/config` 会明确返回 `push_enabled=false`，界面显示未启用。

生成一对 VAPID 密钥（写进 `apps/backend/.env`，私钥不要提交或贴进聊天）：

```bash
cd apps/backend
.venv/bin/python - <<'PY'
import base64
from py_vapid import Vapid
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
v = Vapid(); v.generate_keys()
pub = base64.urlsafe_b64encode(
    v.public_key.public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
).rstrip(b"=").decode()
priv = base64.urlsafe_b64encode(
    v.private_key.private_numbers().private_value.to_bytes(32, "big")
).rstrip(b"=").decode()
print("VAPID_PUBLIC_KEY=" + pub)
print("VAPID_PRIVATE_KEY=" + priv)
PY
```

然后在 `.env` 补 `VAPID_PUBLIC_KEY`、`VAPID_PRIVATE_KEY`、`VAPID_SUBJECT="mailto:you@example.com"`，重启后端。推送 worker 随后台进程启动（间隔 `AMETRINE_MOBILE_PUSH_SECONDS`，默认 5 秒；<=0 关闭）。

## 4. 配对手机

1. 桌面浏览器登录 Ametrine → **设置 → 移动设备** → 生成配对码（10 位、10 分钟有效、单次使用；配置了 `MOBILE_PUBLIC_URL` 时同时给可复制的 `/m/pair?code=…` 链接）。
2. 手机打开该链接或手动打开 `/m/pair` 并输入配对码 + 设备名；成功后设备令牌只存手机端本地存储，服务端只有 SHA-256 哈希。
3. 进入 `/m` 查看待处理、任务与详情；回答/批准、按当前阶段允许的动作控制任务；配置了推送后，在页面里点「启用通知」并允许浏览器通知。
4. 手机主屏安装：iOS Safari 分享 →「添加到主屏幕」；Android Chrome 菜单 →「安装应用」/「添加到主屏幕」。
5. 不再使用或丢失手机：回到桌面 **设置 → 移动设备** 点撤销（或手机内「退出此设备」）；撤销立即 401 回到配对页，并清理该设备的推送订阅。

## 5. 排障

- **配对页打不开 / 找不到地址**：确认手机与 Mac 在同一 tailnet、`tailscale serve status` 正常、Mac 未睡眠；`MOBILE_PUBLIC_URL` 只是给设置页拼链接，不影响你手动输入配对码。
- **配对码无效**：重新生成；10 分钟过期或已使用都会统一提示无效（不区分原因）；连续输错过多会短暂 429。
- **推送不可用**：检查 `GET /api/mobile/config` 的 `reason`（`not_configured` / `invalid_config`）；iOS 必须添加到主屏幕；通知权限需用户主动允许；确认手机能访问推送服务且未处于省电限制。
- **收不到通知但界面有数据**：推送只叫醒且只含通用标题；先看 `/m` 刷新结果；检查 `mobile_push_delivery` 状态与订阅是否被 404/410 停用。
- **撤销/登出后仍停留在页面**：下一次请求会 401 并自动清令牌回配对页；旧设备令牌无法访问任何桌面接口。

## 6. 安全提醒

- 设备令牌等同该设备的收件箱与任务控制权限，长期有效但可单台撤销；账号停用、改密/换角色导致的 `token_version` 变化会让全部移动设备重新配对。
- 不要把 `VAPID_PRIVATE_KEY` 写进前端、日志、提交或截图；配对码 10 分钟过期且单次使用。
- 手机浏览器上的令牌受 HTTPS 同源存储保护（与现有 Web 登录同一模型）；请给手机设置锁屏，不在公用设备上配对。
