import { ApiError } from "../api/client";

/** 原生选择器不可用（后端 501）才回退目录浏览器；其他错误原样展示。 */
export function shouldFallbackToFolderBrowser(error: unknown): boolean {
  return error instanceof ApiError && error.status === 501;
}
