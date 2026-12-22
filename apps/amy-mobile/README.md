# Amy Mobile（Expo）

Ametrine 的独立移动端收件箱，应用名 **Amy**：配对桌面端 Ametrine 后查看待处理注意力、任务与证据，并执行阶段允许的任务控制；复用 `/api/mobile/*` 契约与设备令牌，不新建账号/后端。

- 接入、配对、HTTPS 入口与真机构建步骤：`docs/compat/AMY_MOBILE.md`
- 本机检查（不需要 Expo 账号 / EAS）：

```bash
npm install
npm run typecheck
npm run lint
npm test
CI=1 npx expo export --platform ios --platform android --output-dir dist
```

- Expo 账号、EAS 项目/`eas.json`、Apple/Android 凭据、真机 development build 与真实推送到达由你按 runbook 完成；本仓库不包含签名/服务账号配置，也不调用 Expo 远端。
