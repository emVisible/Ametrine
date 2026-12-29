/** 政策层开关：Ametrine bundle 工具组被禁用时，插件不注册工具（声明仍在）。 */
export function bundleToolsDisabled() {
  return String(process.env.AMETRINE_AGENT_BUNDLE_TOOLS_DISABLED || '').trim() === '1'
}
