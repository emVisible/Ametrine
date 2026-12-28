# Amy（Expo）移动端接入与构建

Amy 是 Ametrine 的独立移动端 **收件箱 App**（Expo / React Native），代码在 `apps/amy-mobile/`。它复用 Ametrine 现有移动端契约（`/api/mobile/*`、设备配对/令牌、收件箱/任务/注意力/项目投影），不新建账号或业务后端；范围覆盖「待你处理、任务控制、项目状态/会话/检查点、给项目主会话发消息与带目标的快速派发」，不做终端/文件/diff/知识库/对话/管理台。

> **账号与远端构建由主人完成**：仓库不包含 Expo 账号、EAS 项目、`eas.json`、签名证书、`google-services.json` 或任何远端推送调用。需要登录/上云/构建真机包的步骤全部列在下面，由你在本机执行；本仓库只做本地代码与静态/单测验证。

## 1. 先准备：手机可达的 HTTPS 入口

Amy 不依赖 Tailscale，也不需要把手机拉进私有网络；它只认你在配对时填写的 **Ametrine HTTPS 基址**。当前 Mac 上 Ametrine 后端只监听 `127.0.0.1:3000`，你需要提供一个从手机可达的 HTTPS 反向代理/隧道指向它（例如自己的 VPS 反代、Cloudflare Tunnel 或其他 HTTPS 隧道；只需暴露 `/api/mobile/*` 或整个后端，保持 Ametrine 本机端口不直接暴露公网）。

- 入口必须使用 **有效 HTTPS 证书**；Amy 只接受 HTTPS（本机调试例外允许 `localhost`/私有网段的 HTTP）。
- 在 `apps/backend/.env` 设置：

```env
# 手机可达的 Ametrine HTTPS 基址（不要带尾部斜杠）；用于生成配对链接和桌面设置页二维码
MOBILE_PUBLIC_URL="https://<你的 HTTPS 入口>"
```

- 重启后端后 `GET /api/mobile/devices` 会返回 `pair_url_configured: true`。
- 可选（Web Push 仍给浏览器 PWA 用，不影响 Amy 原生推送）：

```env
# Expo Push API；默认官方端点，测试/代理可改
EXPO_PUSH_URL="https://exp.host/--/api/v2/push/send"
# 仅当 Expo 项目启用了 Push Security（Enhanced Push Security）时填写
EXPO_ACCESS_TOKEN=""
```

后端迁移 head 为 `n0c1d2e3f4a5`（`cd apps/backend && .venv/bin/alembic upgrade head`）。

## 2. 配对 Amy 与 Ametrine

1. 桌面浏览器登录 Ametrine → **设置 → 移动设备**。
2. 页面「手机访问地址（二维码/链接）」预填 `MOBILE_PUBLIC_URL`（未配置时默认 `http://localhost:3000`）；也可以改成手机可达的其他地址（HTTPS，或本机/私有网段的 HTTP 开发地址）。
   - **USB 调试（最快）**：手机连上电脑后执行 `adb reverse tcp:3000 tcp:3000`，地址保持 `http://localhost:3000`，生成配对码即可看到二维码。
   - **不插线/局域网或公网**：在地址框填手机可达的 HTTPS 反转/隧道入口，二维码和复制链接都会使用该地址。
3. 点「生成配对码」后显示二维码（内容为 `<base>/m/pair?code=XXXXX-XXXXX`，10 分钟内有效、单次使用）与配对码/复制链接。
4. Amy 打开后有两种配对方式：
   - **扫描桌面二维码（推荐）**：允许相机权限后扫描即可，**扫到有效配对链接会自动完成配对并进入收件箱**，不需要再手填地址/码/点确认。
   - **手动**：配对页默认只突出扫码按钮；点「无法扫码？手动输入地址和配对码」展开基址、配对码 `XXXXX-XXXXX`、设备名表单。
5. 配对成功后设备令牌只保存在系统安全存储（iOS Keychain / Android Keystore），桌面「设置 → 移动设备」可看到设备与推送通道数量并随时撤销。

> 本轮起 Amy 使用 `react-native-svg` 绘制自绘图标并更新了 App/自适应/启动页/通知图标；这些属于原生资源与依赖变更，**只在 Metro 里刷新不够**，需要在电脑上重新执行一次本地构建安装（`cd apps/amy-mobile && npx expo run:android --device` 选你的手机；若之前有旧 `expo run:android` 终端先 Ctrl+C 停掉）。之后只改 JS/TS 才可继续用 Metro 刷新。

## 3. 本机开发与验证（不需要账号）

```bash
cd apps/amy-mobile
npm install
npm run typecheck    # tsc --noEmit
npm run lint         # eslint .
npm test             # jest-expo：helpers/client/store/push/AttentionCard
CI=1 npx expo export --platform ios --platform android --output-dir dist   # 校验 Metro/Hermes 打包
npx expo start       # 可选：本地预览；Expo Go 可看 UI/配对/收件箱，但远程推送需要开发构建
```

本地调试真机连局域网后端时，配对页允许填 `http://<Mac 私有网段 IP>:<port>`；正式使用请配置 HTTPS 入口。
手动执行 `cd android && ./gradlew assembleDebug` 时注意：若 Expo CLI 的 Metro 因 8081/8082 被占用跑在别的端口（如 8083），必须带 `-PreactNativeDevServerPort=<端口>`，否则构建出的 APK 会去连 `localhost:8081` 而卡在启动页；正常用 `npx expo run:android --device` 会由 CLI 自动传入该参数。

## 4. 需要你完成的 Expo / 账号 / 真机步骤

当前状态：Expo 项目已创建并链接到 `@thawn32/amy`（`app.json` 的 `extra.eas.projectId = dd834918-613a-44d5-9f08-60c495c8598c`、`owner = thawn32`，由 `eas init --id ...` 写入）；本地重新构建的 APK 已把该 `app.config` 嵌入并安装到手机验证（原有配对数据保留）。本地构建时 expo-constants 的 Gradle 任务每次都会从 app.json 重新生成 `app.config` 打进 APK，**以后改完 app.json/projectId 仍需重新本地构建安装一次**才能生效。`expo-camera` 已关闭麦克风/录音权限（只保留 CAMERA），下次 prebuild 后生效。

仍需你完成：

1. **App 标识符 / Expo 项目**：`app.json` 中的 `com.ametrine.amy` 是占位 bundle id / Android package；上架或注册推送前改成你拥有的标识（改了包名要同步 Firebase 应用）。若换 Expo 账号/项目，改 `app.json` 的 `extra.eas.projectId` 与 `owner`。
2. **iOS**：需要 Apple Developer Program（$99/年）配置证书与 APNs Key；由 EAS 或 Xcode 管理签名。iOS 真机远程通知必须使用 development/release build，而不是 Expo Go；还需要在 EAS 上传 APNs Key。
3. **Android FCM（真机推送必需）**：
   - 在 Firebase 控制台创建/进入项目 → 添加 Android 应用（包名 `com.ametrine.amy`）→ 下载 `google-services.json` 放到 `apps/amy-mobile/google-services.json`（已在 `.gitignore` 排除，**不要提交**）；`app.json` 的 `android.googleServicesFile` 已指向 `./google-services.json`，缺文件时 prebuild 会报错，缺 Firebase 配置时点「开启通知」授权后会明确提示，而不会登记假 token。
   - 说明：`google-services.json` 不是要装到手机上的 App，只是让 Amy（内置 Firebase SDK）向 Google 注册并换取 FCM device token 的配置；后台送达由 Expo Push Service 经 FCM 推给设备。**手机不需要安装 Google Play 商店**，但需要设备上 Google Play services（GMS）可用；纯 HMS/无 GMS 的华为设备 FCM 不可用，需要改用华为 Push Kit（HMS），Expo Push 不覆盖 HMS。
   - 在 EAS 上传 FCM V1 服务账号密钥，否则 Expo Push Service 无法把通知投递到 FCM：`npx --yes eas-cli@latest credentials --platform android` 选 Push Notifications (FCM V1) 上传 Firebase 服务账号私钥 JSON（Firebase 控制台 → 项目设置 → 服务账号 → 生成新私钥），或在 expo.dev → `@thawn32/amy` → Credentials 上传 Service Account JSON。
4. **本地开发构建 / 真机安装**：放好 `google-services.json` 后先 `npx expo prebuild --platform android --no-install`（把 FCM 配置与相机权限同步进 android 工程；相机仅申请 CAMERA，不申请录音权限；`google-services.json` 会被复制到 `android/app/` 并启用 `com.google.gms.google-services` 插件），再 `npx expo run:android --device` 选手机。如需 EAS 云构建，需在 EAS 通过 `GOOGLE_SERVICES_JSON` 文件环境变量提供该文件（不要提交），再创建 `eas.json` 并运行 `npx eas-cli@latest build --profile development`。
5. **开启通知**：在 Amy 配对进入收件箱后点「开启通知」，或在设置页点「开启通知」；首次会请求系统通知权限并获取 Expo push token，登记到 `POST /api/mobile/push/native-tokens`。若未配置 EAS Project ID 会明确显示未配置提示、不请求权限；若缺 Firebase 配置或网络失败会在横幅/设置页显示具体原因。

## 5. 推送行为与安全边界

- 后端 `src/mobile/push.py` 的 worker 同时向 Web Push 订阅（PWA）和 `mobile_push_token`（Amy）投递**同一个通用最小载荷**：通用标题 + `notification_id/attention_id/task_id/kind/tag/url`；不含任务标题、正文、摘要或个人内容。
- Amy 通知点击/冷启动会路由到对应注意力（收件箱高亮）或任务详情；仅用户点击「开启通知」才申请权限。
- 退出设备（Amy 设置页或桌面撤销）会撤销设备令牌并级联清理推送 token/投递；401 立即清会话回到配对页。
- 在 Amy 设置页关闭通知会注销服务端 token 并清掉本地登记；即使系统通知权限仍开着，下次启动也不会自动重新开启，需要你再次点「开启通知」。收件箱横幅与设置页共享同一份通知状态，不会出现两处开关不一致。
- 项目界面（任务页项目入口/项目详情）全部走设备令牌 `/api/mobile/projects*` 投影：只返回安全 id/名称/状态/摘要/检查点/任务，不返回本机路径、内部 meta 或完整上下文；给主会话发消息写 `plugin_audit(profile="mobile-project")`，不落正文。快速派发的目标选择支持 `auto`（默认省略，兼容旧请求体）、`existing_session`（携带同项目 `session_id`）与 `new_session`。
- 路由：未配对时 `/` 会被引导到 `/pair`；通知点击携带注意力 id 时进入收件箱并高亮对应卡片，仅携带任务 id 时进入任务详情。
- 图标与操作（v1.4）：底部 Tab（收件箱/任务/设置）为自绘线性图标，选中项带 accent 胶囊底；收件箱/任务页有刷新按钮 + 下拉刷新 + 骨架首屏；注意力卡片按类型带徽标图标与时间，审批/拒绝/发送回答带图标；任务详情带下拉刷新，Continue/Retry/Complete/Stop/发送指示/忽略检查均带对应图标与按钮内加载态，`steer`/忽略原因发送成功后清空输入；通知权限被拒时横幅与设置页均可「打开系统设置」；设置页设备信息、语言、关于、退出均有图标与选中态；扫码弹层有取景框。
- 通知权限状态（v1.5）：从未申请过（或 `canAskAgain=true`）时按「未开启」展示，点「开启通知」才弹系统权限；只有系统不再允许弹窗（`canAskAgain=false`）才显示被拒并引导打开系统设置。已有缓存但轮询失败时收件箱/任务/详情顶部显示错误与重试；深色模式主按钮使用深色字（`inkInverse`）。
- 轮询兜底（v1.7）：若远程推送未开启/不可用（如无可用 GMS 的华为机），前台仍有 4 秒轮询；发现**新的**待处理注意力时发一条本地通知（通用标题含数量、正文为空、带 `attention_id`，点击定位收件箱高亮对应卡片，与远程通知同一路由）；首次挂载会把已有注意力记为基线不打扰。用户主动「关闭通知」后轮询提醒也保持静默（`amy.pushDisabled`），远程推送已开启（`state==="on"`）时不重复发。收件箱 Tab 显示待处理数量角标。限制：仅 App 进程活跃/前台期间生效，杀后台或锁屏后不会轮询；需要后台兜底需另做 WorkManager 周期任务（Android 最短约 15 分钟）或 HMS Push。
- 推送超时（v1.7）：`enablePushNotifications` 对通知渠道（6s）、FCM 设备令牌（8s）、Expo Push 服务（12s）分别限时，超时及缺 Firebase 均显示中英文可执行提示（GMS 无响应/不可达时建议检查 Google Play 服务后台/VPN，或改用华为 HMS），按钮加载态保留文字。
- 已知限制：Mac 休眠/离线时无法连接或接收新通知；无离线队列；无自建 Relay/E2EE（如需要另立 Shape）；Expo 推送只处理 ticket 级错误（`DeviceNotRegistered` 停用 token），不做 receipt 二次查询；通知不撤回已送达项；iOS 后台/锁屏到达依赖 APNs 与系统策略。
- 本仓库没有调用过真实 Expo Push / APNs / FCM 网络端点；真机推送到达需在真机验收。
