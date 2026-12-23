// src/hooks/useAuth.ts
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { authAPI } from '../api/auth'
import { useToast } from './useToast'
import { t as translate } from '../i18n'
import useAuthStore from '../stores/useAuthStore'
import type { CurrentUser } from '../types/user'

export function useLogin() {
  const login = useAuthStore((state) => state.login)
  const queryClient = useQueryClient()

  return useMutation({
    mutationFn: authAPI.login,
    onSuccess: async (data) => {
      login({ token: data.access_token })

      const user = await authAPI.getCurrentUser()
      login({ user, token: data.access_token })

      queryClient.invalidateQueries()
    },
  })
}

export function useCurrentUser() {
  const token = useAuthStore((state) => state.token)

  return useQuery<CurrentUser>({
    queryKey: ['currentUser'],
    queryFn: () => authAPI.getCurrentUser(),
    // 401 时 apiClient 已经 logout()，这里只需要 enabled 变 false 并让 ProtectedRoute 跳转
    enabled: !!token,
    staleTime: 5 * 60 * 1000,
    retry: false,
  })
}

/**
 * 单一的管理员判定口径。
 *
 * 后端的建/删知识库与集合、租户与成员变更、授权与配额现在全部只允许管理员，
 * 前端如果继续给普通用户渲染这些按钮，点下去只会收到一个 403 toast。
 * 守卫路由用 requiredRoles，界面内的动作可见性用这个 —— 都读同一份 permissions。
 */
export function useIsAdmin(): boolean {
  const { data } = useCurrentUser()
  return !!data?.permissions?.includes('admin')
}

/** 我加入的租户列表（活动租户切换器）。 */
export function useMyTenants(enabled = true) {
  const token = useAuthStore((s) => s.token)
  return useQuery({
    queryKey: ['auth', 'tenants'],
    queryFn: () => authAPI.getMyTenants(),
    enabled: enabled && !!token,
    staleTime: 30_000,
  })
}

/** 切换活动租户：服务端签发带 tid 的新令牌；随后清标记让全部查询按新租户重取。 */
export function useSwitchTenant() {
  const login = useAuthStore((s) => s.login)
  const queryClient = useQueryClient()
  const { toast } = useToast()
  return useMutation({
    mutationFn: (tenantId: number) => authAPI.switchTenant(tenantId),
    onSuccess: (data) => {
      login({ token: data.access_token })
      queryClient.invalidateQueries()
    },
    onError: (error: Error) => {
      toast(translate('nav.tenantSwitchFailed', { msg: error.message }), 'error')
    },
  })
}