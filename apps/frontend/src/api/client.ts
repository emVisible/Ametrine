// src/api/client.ts
import useAuthStore from "../stores/useAuthStore"
import { t } from "../i18n"
import { API_BASE } from './base'

interface RequestOptions {
  method?: string
  body?: unknown
  headers?: Record<string, string>
  /** 401 来自请求体里的短时令牌（如离线授权包）而不是登录会话时，保留登录态并透出服务端原因。 */
  preserveSession?: boolean
}

interface ApiResponse<T> {
  code: number
  message: string
  data: T
}

/** 401 用类型而不是字符串来识别，避免调用方靠 message.includes('401') 猜。 */
export class UnauthorizedError extends Error {
  constructor() {
    super(t('errors.unauthorized'))
    this.name = 'UnauthorizedError'
  }
}

/**
 * 非 2xx 响应的统一错误类型：HTTP status 是机器契约，message 只负责展示。
 * 调用方按 status/可选 code 分支，不再对错误文案做 includes 猜测。
 */
export class ApiError extends Error {
  readonly status: number
  readonly code?: string
  readonly detail?: unknown

  constructor(status: number, message: string, options: { code?: string; detail?: unknown } = {}) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    if (options.code) this.code = options.code
    this.detail = options.detail
  }
}

interface ParsedError {
  message: string
  code?: string
  detail?: unknown
}

async function readError(response: Response): Promise<ParsedError> {
  // 只读一次 body：先按文本取，再尝试解析出后端几种错误形状
  // （自建端点的 {code,message,data}、FastAPI 的 {detail} 与可选字符串 code）
  const raw = await response.text().catch(() => '')
  let message = raw
  let code: string | undefined
  let detail: unknown
  if (raw) {
    try {
      const parsed = JSON.parse(raw) as { message?: unknown; detail?: unknown; code?: unknown }
      const text = [parsed.message, parsed.detail].find((v) => typeof v === 'string')
      if (text) message = text
      if (typeof parsed.code === 'string' && parsed.code) code = parsed.code
      if (parsed.detail !== undefined) detail = parsed.detail
    } catch {
      /* 不是 JSON，原样透出 */
    }
  }
  return {
    message: message || t('errors.fallback', { status: response.status }),
    code,
    detail,
  }
}

export async function apiClient<T>(endpoint: string, options: RequestOptions = {}): Promise<T> {
  const { method = 'GET', body, headers = {} } = options

  const token = useAuthStore.getState().token

  const config: RequestInit = {
    method,
    headers: {
      'Content-Type': 'application/json',
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...headers,
    },
  }

  if (body && method !== 'GET') {
    config.body = JSON.stringify(body)
  }

  const response = await fetch(`${API_BASE}${endpoint}`, config)

  if (response.status === 401) {
    if (options.preserveSession) {
      const parsed = await readError(response)
      throw new ApiError(401, parsed.message, parsed)
    }
    // token 过期：清掉登录态即可，ProtectedRoute 订阅同一 store 会完成跳转，
    // 不需要 window.location 整页刷新（那会丢掉 SPA 已加载的状态）
    useAuthStore.getState().logout()
    throw new UnauthorizedError()
  }

  if (!response.ok) {
    const parsed = await readError(response)
    throw new ApiError(response.status, parsed.message, parsed)
  }

  const result: ApiResponse<T> = await response.json()
  return result.data
}

/** 取二进制响应（图片/PDF 预览），错误处理与 apiClient 一致；不包 JSON 信封。 */
export async function apiClientBlob(endpoint: string): Promise<Blob> {
  const token = useAuthStore.getState().token
  const response = await fetch(`${API_BASE}${endpoint}`, {
    headers: token ? { Authorization: `Bearer ${token}` } : {},
  })
  if (response.status === 401) {
    useAuthStore.getState().logout()
    throw new UnauthorizedError()
  }
  if (!response.ok) {
    const parsed = await readError(response)
    throw new ApiError(response.status, parsed.message, parsed)
  }
  return response.blob()
}
