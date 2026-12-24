// src/types/user.ts
export interface User {
  id: number
  name: string
  email: string | null
  avatar_url: string | null
  is_active: boolean
  role_id: number
  tenant_id: number | null
  personal_tenant_id?: number | null
  preferences: Record<string, unknown> | null
  system_prompt: string | null
  // 用量三项由服务端**现算**后填进响应（与 /api/current 同一口径）。
  // 以前它们读的是 user 表上三列「有人读、没人写」的死字段，
  // 所以设置页与个人主页的用量条对谁都是 0。
  daily_token_used: number
  daily_token_limit: number
  monthly_token_used: number
  monthly_token_limit: number
  total_token_used: number
  created_at: string
  last_login_at: string | null
}

export interface CurrentUser {
  id: number
  name: string
  email: string
  tenant_id?: number | null
  active_tenant_id?: number | null
  personal_tenant_id?: number | null
  tenant_mode?: string | null
  /** 租户 ID → 租户内角色（owner/admin/member）；个人租户等也可能在列 */
  tenant_roles?: Record<string, string> | null
  /** 租户 ID → 生效能力包（内置角色 + 自定义角色追加） */
  tenant_capabilities?: Record<string, string[]> | null
  permissions: string[]
  preferences?: Record<string, unknown> | null
  /** 当前系统推理模式；聊天页顶部要显示本地 / 远端标识 */
  inference_mode?: "local" | "remote" | null
  inference_models?: Partial<
    Record<
      "llm" | "embedding" | "rerank",
      { model: string; provider_name?: string; provider_kind?: string }
    >
  >
  daily_token_used: number
  daily_token_limit: number
  monthly_token_used: number
  monthly_token_limit: number
  daily_unlimited: boolean
  monthly_unlimited: boolean
}

export interface UserListResponse {
  users: User[]
  total: number
  offset: number
  limit: number
}