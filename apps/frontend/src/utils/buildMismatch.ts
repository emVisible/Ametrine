/** 判断运行中的后端构建指纹是否与前端期望不一致；任何一侧缺失都不误报。 */
export function isBuildMismatch(
  expected: string | null | undefined,
  actual: string | null | undefined,
): boolean {
  const left = (expected ?? "").trim();
  const right = (actual ?? "").trim();
  return Boolean(left && right && left !== right);
}
