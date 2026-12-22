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

- 品牌与图标：App 图标/自适应前景/单色/启动页（浅/深）/通知图标由 Amy Open Seam mark（`apps/frontend/src/assets/amy-logo.svg`）派生；App 内 Tab 与操作按钮使用与桌面端同源的 24 网格 SVG 图标（`src/components/icons.tsx`，依赖 `react-native-svg`，改动后需重新原生构建）。
- Expo 账号、EAS 项目/`eas.json`、Apple/Android 凭据、真机 development build 与真实推送到达由你按 runbook 完成；本仓库不包含签名/服务账号配置，也不调用 Expo 远端。
