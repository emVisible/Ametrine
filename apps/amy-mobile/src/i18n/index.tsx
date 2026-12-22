import AsyncStorage from "@react-native-async-storage/async-storage";
import { getLocales } from "expo-localization";
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react";

export type Lang = "zh" | "en";

const zh = {
  appName: "Amy",
  cancel: "取消",
  retry: "重试",
  refresh: "刷新",
  loading: "加载中…",
  close: "关闭",
  "pair.title": "连接 Ametrine",
  "pair.subtitle": "配对后，Amy 会在这台手机上接收待处理事项与任务状态。",
  "pair.scanButton": "扫描桌面二维码",
  "pair.scanHint": "在电脑 Ametrine 的 设置 → 移动设备 生成配对二维码。",
  "pair.serverLabel": "Ametrine 地址",
  "pair.serverPlaceholder": "https://ametrine.example.com",
  "pair.codeLabel": "配对码",
  "pair.codePlaceholder": "XXXXX-XXXXX",
  "pair.deviceNameLabel": "设备名称",
  "pair.pairButton": "完成配对",
  "pair.pairing": "配对中…",
  "pair.scanTitle": "扫描配对二维码",
  "pair.scanPermissionTitle": "需要相机权限",
  "pair.scanPermissionBody": "请允许 Amy 使用相机来扫描 Ametrine 的配对二维码。",
  "pair.scanPermissionButton": "允许使用相机",
  "pair.scanAgain": "重新扫描",
  "pair.manualToggle": "无法扫码？手动输入地址和配对码",
  "pair.invalidQr": "这不是有效的 Ametrine 配对二维码",
  "pair.invalidUrl": "地址需要是 HTTPS（本机开发可用 localhost / 私有网段）",
  "pair.needBaseUrl": "请先填写 Ametrine 地址",
  "pair.needCode": "请填写配对码",
  "pair.invalidCode": "配对码格式不正确（10 位，如 XXXXX-XXXXX）",
  "pair.error": "配对失败：{msg}",
  "pair.expiredHint": "配对码 10 分钟内有效且只能使用一次。",
  "tabs.inbox": "收件箱",
  "tabs.tasks": "任务",
  "tabs.settings": "设置",
  "inbox.title": "收件箱",
  "inbox.greeting": "你好，{name}",
  "inbox.subtitle": "Amy 在等你处理",
  "inbox.pendingTitle": "待你处理",
  "inbox.pendingEmpty": "没有需要你处理的事项",
  "inbox.tasksTitle": "最近任务",
  "inbox.tasksEmpty": "还没有任务",
  "inbox.loadFailed": "加载失败：{msg}",
  "inbox.actionFailed": "操作失败：{msg}",
  "inbox.needsYou": "需要你",
  "inbox.pushTitle": "开启通知",
  "inbox.pushDesc":
    "离开 App 时也能及时收到待处理提醒（只显示通用标题，不含正文）。",
  "inbox.pushEnable": "开启通知",
  "inbox.pushWorking": "处理中…",
  "inbox.pushEnabled": "通知已开启",
  "inbox.pushDenied": "通知权限已被拒绝，请在系统设置里允许。",
  "inbox.pushMissingProject":
    "尚未配置 EAS Project ID，需要你在本机完成 Expo 项目配置后再启用通知。",
  "inbox.pushUnsupported": "当前环境不支持远程通知（需要真机开发构建）。",
  "inbox.pushError": "通知设置失败：{msg}",
  "attention.kindQuestion": "提问",
  "attention.kindApproval": "审批",
  "attention.kindReview": "待确认",
  "attention.kindBlocked": "受阻",
  "attention.kindFailed": "已失败",
  "attention.kindProactive": "主动候选",
  "attention.kindGeneric": "需要处理",
  "attention.allowOnce": "允许一次",
  "attention.reject": "拒绝",
  "attention.answerPlaceholder": "输入回答…",
  "attention.sendAnswer": "回答",
  "tasks.title": "任务",
  "connection.label": "连接方式",
  "connection.tailscale": "Tailscale 私有连接",
  "connection.tailscaleHint": "通过 Tailscale 地址连接 Ametrine；请保持手机 Tailscale 开启。",
  "connection.localhost": "本机转发（USB）",
  "connection.localhostHint": "通过本机转发（如 adb reverse）连接；拔线或转发失效会断开。",
  "connection.lan": "局域网连接",
  "connection.lanHint": "与电脑处于同一局域网；电脑 IP 变化后需要重新配对。",
  "connection.https": "HTTPS 反向代理",
  "connection.httpsHint": "通过 HTTPS 隧道或反向代理连接 Ametrine。",
  "connection.custom": "自定义地址",
  "connection.customHint": "通过当前保存的服务器地址连接。",
  "connection.none": "未连接",
  "connection.noneHint": "尚未配对 Ametrine 服务器。",
  "tasks.empty": "还没有任务",
  "tasks.loadFailed": "加载失败：{msg}",
  "dispatch.entry": "派发任务",
  "dispatch.title": "派发任务",
  "dispatch.hint": "说清要做什么，项目、交付契约与审批默认值可调整",
  "dispatch.goalLabel": "要做什么",
  "dispatch.goalPlaceholder": "例如：调研一下 X，输出一份对比报告",
  "dispatch.projectLabel": "项目",
  "dispatch.defaultProject": "默认项目",
  "dispatch.presetLabel": "交付契约",
  "dispatch.presetStandard": "标准",
  "dispatch.presetReport": "报告 / 文档",
  "dispatch.presetCode": "代码改动",
  "dispatch.approvalLabel": "审批策略",
  "dispatch.approvalStandard": "标准审批",
  "dispatch.approvalStrict": "严格审批",
  "dispatch.strictHint": "关键步骤需要你确认",
  "dispatch.advanced": "高级选项",
  "dispatch.titleLabel": "标题（可选）",
  "dispatch.titlePlaceholder": "留空自动取目标首行",
  "dispatch.acceptanceLabel": "验收标准（每行一条）",
  "dispatch.acceptanceDefault": "完成用户目标并回报结果\n说明验证方式与产出",
  "dispatch.summary": "派发到 {project} · {preset} · {policy}",
  "dispatch.submit": "派发任务",
  "dispatch.submitting": "派发中…",
  "dispatch.failed": "派发失败：{msg}",
  "dispatch.optionsFailed": "选项读取失败：{msg}",
  "dispatch.memoryLabel": "将带入的记忆",
  "dispatch.memoryHint": "默认带入勾选的记忆，可点按取消；只带入你保留的条目。",
  "dispatch.memoryEmpty": "没有找到相关记忆",
  "dispatch.memoryLoading": "正在查找相关记忆…",
  "dispatch.memoryFailed": "记忆召回失败，仍可派发",
  "task.title": "任务详情",
  "task.goal": "目标",
  "task.acceptance": "验收标准",
  "task.reportTitle": "最新交付报告",
  "task.noReport": "还没有报告",
  "task.reportEmpty": "（无摘要）",
  "task.preflightFailedTitle": "交付前检查未通过",
  "task.waiverPlaceholder": "忽略原因（必填，将留痕）",
  "task.waiveAndDone": "忽略检查并完成",
  "task.actionsTitle": "任务控制",
  "task.actionContinue": "继续",
  "task.actionRetry": "重试",
  "task.actionStop": "停止",
  "task.actionSteer": "补充指示",
  "task.actionDone": "完成",
  "task.steerPlaceholder": "输入补充指示…",
  "task.sendSteer": "发送指示",
  "task.stopConfirmTitle": "停止任务？",
  "task.stopConfirmMessage": "会终止当前运行；可在之后继续或重试。",
  "task.stopConfirm": "停止",
  "task.evidenceTitle": "证据",
  "task.eventsTitle": "最近事件",
  "task.loadFailed": "加载失败：{msg}",
  "task.actionFailed": "操作失败：{msg}",
  "task.notFound": "任务不存在或已被删除",
  "task.noEvidence": "暂无证据",
  "task.noEvents": "暂无事件",
  "task.contract": "交付契约：{preset} v{version}",
  "stage.queued": "排队中",
  "stage.working": "进行中",
  "stage.needsYou": "需要你",
  "stage.reviewReady": "待审阅",
  "stage.done": "已完成",
  "stage.failed": "失败",
  "stage.blocked": "受阻",
  "stage.interrupted": "已中断",
  "stage.cancelled": "已取消",
  "report.ready": "有结果",
  "report.progress": "进行中",
  "report.waiting": "等待中",
  "report.blocked": "受阻",
  "report.failed": "失败",
  "report.dropped": "已丢弃",
  "settings.title": "设置",
  "settings.deviceTitle": "当前设备",
  "settings.user": "用户",
  "settings.device": "设备",
  "settings.server": "服务器",
  "settings.connection": "连接方式",
  "settings.notificationsTitle": "通知",
  "settings.notificationsOn": "通知已开启",
  "settings.notificationsOff": "通知未开启",
  "settings.enableNotifications": "开启通知",
  "settings.disableNotifications": "关闭通知",
  "settings.disablePushConfirmTitle": "关闭通知？",
  "settings.disablePushConfirmMessage":
    "之后 Amy 不再在这台手机上收到推送；仍可在 App 内查看。",
  "settings.language": "语言",
  "settings.logout": "退出此设备",
  "settings.logoutConfirmTitle": "退出这台设备？",
  "settings.logoutConfirmMessage":
    "将撤销本设备的令牌；再次使用需要重新配对。",
  "settings.logoutFailed": "退出失败：{msg}",
  "settings.about": "关于 Amy",
  "settings.version": "版本 {version}",
  "settings.openSystemSettings": "打开系统设置",
  "settings.working": "处理中…",
  "notifications.channelName": "Amy 待处理提醒",
  "notify.pollTitle": "Amy 有 {count} 项待你处理",
  "error.unknown": "未知错误",
  "notFound.title": "页面不存在",
  "notFound.action": "回到收件箱",
} as const;

export type MsgKey = keyof typeof zh;

const en: Record<MsgKey, string> = {
  appName: "Amy",
  cancel: "Cancel",
  retry: "Retry",
  refresh: "Refresh",
  loading: "Loading…",
  close: "Close",
  "pair.title": "Connect Ametrine",
  "pair.subtitle":
    "Once paired, Amy receives pending items and task status on this phone.",
  "pair.scanButton": "Scan desktop QR code",
  "pair.scanHint":
    "Generate a pairing QR in desktop Ametrine → Settings → Mobile devices.",
  "pair.serverLabel": "Ametrine server URL",
  "pair.serverPlaceholder": "https://ametrine.example.com",
  "pair.codeLabel": "Pairing code",
  "pair.codePlaceholder": "XXXXX-XXXXX",
  "pair.deviceNameLabel": "Device name",
  "pair.pairButton": "Pair",
  "pair.pairing": "Pairing…",
  "pair.scanTitle": "Scan pairing QR",
  "pair.scanPermissionTitle": "Camera permission needed",
  "pair.scanPermissionBody":
    "Allow Amy to use the camera to scan Ametrine's pairing QR code.",
  "pair.scanPermissionButton": "Allow camera",
  "pair.scanAgain": "Scan again",
  "pair.manualToggle": "Can't scan? Enter address and code manually",
  "pair.invalidQr": "This is not a valid Ametrine pairing QR code",
  "pair.invalidUrl":
    "URL must be HTTPS (localhost / private networks allowed for local dev)",
  "pair.needBaseUrl": "Enter the Ametrine server URL first",
  "pair.needCode": "Enter the pairing code",
  "pair.invalidCode": "Invalid pairing code format (10 chars, e.g. XXXXX-XXXXX)",
  "pair.error": "Pairing failed: {msg}",
  "pair.expiredHint": "The code is valid for 10 minutes and single-use.",
  "tabs.inbox": "Inbox",
  "tabs.tasks": "Tasks",
  "tabs.settings": "Settings",
  "inbox.title": "Inbox",
  "inbox.greeting": "Hello, {name}",
  "inbox.subtitle": "Amy has things for you",
  "inbox.pendingTitle": "Needs you",
  "inbox.pendingEmpty": "Nothing needs your attention right now",
  "inbox.tasksTitle": "Recent tasks",
  "inbox.tasksEmpty": "No tasks yet",
  "inbox.loadFailed": "Failed to load: {msg}",
  "inbox.actionFailed": "Action failed: {msg}",
  "inbox.needsYou": "Needs you",
  "inbox.pushTitle": "Enable notifications",
  "inbox.pushDesc":
    "Get notified when something needs you (generic title only, no content).",
  "inbox.pushEnable": "Enable notifications",
  "inbox.pushWorking": "Working…",
  "inbox.pushEnabled": "Notifications enabled",
  "inbox.pushDenied":
    "Notification permission was denied; allow it in system settings.",
  "inbox.pushMissingProject":
    "EAS Project ID is not configured yet; finish local Expo project setup before enabling remote push.",
  "inbox.pushUnsupported":
    "Remote notifications are unavailable here (a dev build on a real device is required).",
  "inbox.pushError": "Notification setup failed: {msg}",
  "attention.kindQuestion": "Question",
  "attention.kindApproval": "Approval",
  "attention.kindReview": "Review",
  "attention.kindBlocked": "Blocked",
  "attention.kindFailed": "Failed",
  "attention.kindProactive": "Proactive candidate",
  "attention.kindGeneric": "Needs attention",
  "attention.allowOnce": "Allow once",
  "attention.reject": "Reject",
  "attention.answerPlaceholder": "Type an answer…",
  "attention.sendAnswer": "Answer",
  "tasks.title": "Tasks",
  "connection.label": "Connection",
  "connection.tailscale": "Tailscale private",
  "connection.tailscaleHint": "Connected to Ametrine through a Tailscale address; keep Tailscale on on your phone.",
  "connection.localhost": "Local forward (USB)",
  "connection.localhostHint": "Connected through a local forward such as adb reverse; unplugging or losing the forward disconnects Amy.",
  "connection.lan": "Local network",
  "connection.lanHint": "Same local network as your computer; re-pair if the computer's IP changes.",
  "connection.https": "HTTPS reverse proxy",
  "connection.httpsHint": "Connected to Ametrine through an HTTPS tunnel or reverse proxy.",
  "connection.custom": "Custom address",
  "connection.customHint": "Connected through the saved server address.",
  "connection.none": "Not connected",
  "connection.noneHint": "Not paired with an Ametrine server yet.",
  "tasks.empty": "No tasks yet",
  "tasks.loadFailed": "Failed to load: {msg}",
  "dispatch.entry": "Dispatch task",
  "dispatch.title": "Dispatch task",
  "dispatch.hint": "Say what to do; project, delivery preset and approval defaults can be adjusted",
  "dispatch.goalLabel": "What to do",
  "dispatch.goalPlaceholder": "e.g. Research X and produce a comparison report",
  "dispatch.projectLabel": "Project",
  "dispatch.defaultProject": "Default project",
  "dispatch.presetLabel": "Delivery preset",
  "dispatch.presetStandard": "Standard",
  "dispatch.presetReport": "Report / doc",
  "dispatch.presetCode": "Code change",
  "dispatch.approvalLabel": "Approval policy",
  "dispatch.approvalStandard": "Standard approval",
  "dispatch.approvalStrict": "Strict approval",
  "dispatch.strictHint": "Key steps require your confirmation",
  "dispatch.advanced": "Advanced options",
  "dispatch.titleLabel": "Title (optional)",
  "dispatch.titlePlaceholder": "Defaults to the first line of the goal",
  "dispatch.acceptanceLabel": "Acceptance criteria (one per line)",
  "dispatch.acceptanceDefault": "Complete the goal and report back\nExplain verification and outputs",
  "dispatch.summary": "Dispatch to {project} · {preset} · {policy}",
  "dispatch.submit": "Dispatch task",
  "dispatch.submitting": "Dispatching…",
  "dispatch.failed": "Dispatch failed: {msg}",
  "dispatch.optionsFailed": "Could not load options: {msg}",
  "dispatch.memoryLabel": "Memories to carry in",
  "dispatch.memoryHint": "Checked memories are carried in by default; tap to exclude any you don't want.",
  "dispatch.memoryEmpty": "No related memories found",
  "dispatch.memoryLoading": "Looking for related memories…",
  "dispatch.memoryFailed": "Memory recall failed; dispatch still works",
  "task.title": "Task",
  "task.goal": "Goal",
  "task.acceptance": "Acceptance criteria",
  "task.reportTitle": "Latest delivery report",
  "task.noReport": "No report yet",
  "task.reportEmpty": "(no summary)",
  "task.preflightFailedTitle": "Preflight checks failed",
  "task.waiverPlaceholder": "Reason for waiving (required, audited)",
  "task.waiveAndDone": "Waive checks & complete",
  "task.actionsTitle": "Task controls",
  "task.actionContinue": "Continue",
  "task.actionRetry": "Retry",
  "task.actionStop": "Stop",
  "task.actionSteer": "Steer",
  "task.actionDone": "Complete",
  "task.steerPlaceholder": "Send a steering instruction…",
  "task.sendSteer": "Send",
  "task.stopConfirmTitle": "Stop the task?",
  "task.stopConfirmMessage":
    "This stops the current run; you can continue or retry later.",
  "task.stopConfirm": "Stop",
  "task.evidenceTitle": "Evidence",
  "task.eventsTitle": "Recent events",
  "task.loadFailed": "Failed to load: {msg}",
  "task.actionFailed": "Action failed: {msg}",
  "task.notFound": "Task not found or deleted",
  "task.noEvidence": "No evidence yet",
  "task.noEvents": "No events yet",
  "task.contract": "Delivery contract: {preset} v{version}",
  "stage.queued": "Queued",
  "stage.working": "Working",
  "stage.needsYou": "Needs you",
  "stage.reviewReady": "Review ready",
  "stage.done": "Done",
  "stage.failed": "Failed",
  "stage.blocked": "Blocked",
  "stage.interrupted": "Interrupted",
  "stage.cancelled": "Cancelled",
  "report.ready": "Ready",
  "report.progress": "In progress",
  "report.waiting": "Waiting",
  "report.blocked": "Blocked",
  "report.failed": "Failed",
  "report.dropped": "Dropped",
  "settings.title": "Settings",
  "settings.deviceTitle": "This device",
  "settings.user": "User",
  "settings.device": "Device",
  "settings.server": "Server",
  "settings.connection": "Connection",
  "settings.notificationsTitle": "Notifications",
  "settings.notificationsOn": "Notifications enabled",
  "settings.notificationsOff": "Notifications off",
  "settings.enableNotifications": "Enable notifications",
  "settings.disableNotifications": "Disable notifications",
  "settings.disablePushConfirmTitle": "Disable notifications?",
  "settings.disablePushConfirmMessage":
    "Amy will stop sending push to this phone; you can still check in-app.",
  "settings.language": "Language",
  "settings.logout": "Sign out this device",
  "settings.logoutConfirmTitle": "Sign out this device?",
  "settings.logoutConfirmMessage":
    "This revokes this device's token; pair again to use it.",
  "settings.logoutFailed": "Sign out failed: {msg}",
  "settings.about": "About Amy",
  "settings.version": "Version {version}",
  "settings.openSystemSettings": "Open system settings",
  "settings.working": "Working…",
  "notifications.channelName": "Amy attention alerts",
  "notify.pollTitle": "Amy has {count} item(s) needing you",
  "error.unknown": "Unknown error",
  "notFound.title": "Page not found",
  "notFound.action": "Back to inbox",
};

const DICTS: Record<Lang, Record<MsgKey, string>> = { zh, en };

export function translate(
  lang: Lang,
  key: MsgKey,
  vars?: Record<string, string | number>,
): string {
  let text: string = DICTS[lang][key] ?? key;
  if (vars) {
    for (const [name, value] of Object.entries(vars)) {
      text = text.replaceAll(`{${name}}`, String(value));
    }
  }
  return text;
}

function detectLang(): Lang {
  try {
    const code = getLocales()[0]?.languageCode;
    return code && code.toLowerCase().startsWith("en") ? "en" : "zh";
  } catch {
    return "zh";
  }
}

interface I18nValue {
  lang: Lang;
  setLang: (lang: Lang) => void;
  t: (key: MsgKey, vars?: Record<string, string | number>) => string;
}

const I18nContext = createContext<I18nValue | null>(null);
const LANG_STORAGE_KEY = "amy.lang";

export function I18nProvider({ children }: { children: ReactNode }) {
  const [lang, setLangState] = useState<Lang>(() => detectLang());

  useEffect(() => {
    let alive = true;
    AsyncStorage.getItem(LANG_STORAGE_KEY)
      .then((saved) => {
        if (alive && (saved === "zh" || saved === "en")) setLangState(saved);
      })
      .catch(() => {});
    return () => {
      alive = false;
    };
  }, []);

  const setLang = useCallback((next: Lang) => {
    setLangState(next);
    void AsyncStorage.setItem(LANG_STORAGE_KEY, next).catch(() => {});
  }, []);

  const t = useCallback(
    (key: MsgKey, vars?: Record<string, string | number>) =>
      translate(lang, key, vars),
    [lang],
  );

  const value = useMemo(() => ({ lang, setLang, t }), [lang, setLang, t]);
  return <I18nContext.Provider value={value}>{children}</I18nContext.Provider>;
}

export function useI18n(): I18nValue {
  const value = useContext(I18nContext);
  if (!value) throw new Error("useI18n must be used inside I18nProvider");
  return value;
}
