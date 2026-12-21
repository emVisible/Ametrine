// src/mobile/useMobileQueries.ts
// 移动收件箱数据钩子：统一 401 清设备令牌、轮询周期与成功后缓存失效。
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  mobileAPI,
  MobileUnauthorizedError,
  type MobileAttentionRespondBody,
  type MobileControlBody,
} from "../api/mobile";
import { useMobileAuthStore } from "../stores/useMobileAuthStore";

async function guardUnauthorized<T>(promise: Promise<T>): Promise<T> {
  try {
    return await promise;
  } catch (error) {
    if (error instanceof MobileUnauthorizedError) {
      useMobileAuthStore.getState().clear();
    }
    throw error;
  }
}

const MOBILE_POLL_MS = 4000;

function useToken(): string | null {
  return useMobileAuthStore((state) => state.token);
}

export function useMobileMe(enabled = true) {
  const token = useToken();
  return useQuery({
    queryKey: ["mobile", "me"],
    queryFn: () => guardUnauthorized(mobileAPI.me(token as string)),
    enabled: enabled && !!token,
    retry: false,
    staleTime: 30_000,
  });
}

export function useMobileConfig() {
  const token = useToken();
  return useQuery({
    queryKey: ["mobile", "config"],
    queryFn: () => guardUnauthorized(mobileAPI.config(token as string)),
    enabled: !!token,
    retry: false,
    staleTime: 30_000,
  });
}

export function useMobileInbox() {
  const token = useToken();
  return useQuery({
    queryKey: ["mobile", "inbox"],
    queryFn: () => guardUnauthorized(mobileAPI.inbox(token as string)),
    enabled: !!token,
    retry: false,
    refetchInterval: MOBILE_POLL_MS,
    refetchIntervalInBackground: false,
    staleTime: 1000,
  });
}

export function useMobileTask(taskId: string | undefined) {
  const token = useToken();
  return useQuery({
    queryKey: ["mobile", "task", taskId ?? ""],
    queryFn: () =>
      guardUnauthorized(mobileAPI.task(token as string, taskId as string)),
    enabled: !!token && !!taskId,
    retry: false,
    refetchInterval: MOBILE_POLL_MS,
    refetchIntervalInBackground: false,
    staleTime: 1000,
  });
}

export function useMobileRespondAttention() {
  const token = useToken();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (vars: { attentionId: string; body: MobileAttentionRespondBody }) =>
      guardUnauthorized(
        mobileAPI.respondAttention(token as string, vars.attentionId, vars.body),
      ),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["mobile", "inbox"] });
      void queryClient.invalidateQueries({ queryKey: ["mobile", "task"] });
    },
  });
}

export function useMobileControlTask() {
  const token = useToken();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (vars: { taskId: string; body: MobileControlBody }) =>
      guardUnauthorized(
        mobileAPI.controlTask(token as string, vars.taskId, vars.body),
      ),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["mobile", "inbox"] });
      void queryClient.invalidateQueries({ queryKey: ["mobile", "task"] });
    },
  });
}

export function useMobileLogout() {
  const token = useToken();
  return useMutation({
    mutationFn: () =>
      guardUnauthorized(mobileAPI.logout(token as string)),
    onSuccess: () => {
      useMobileAuthStore.getState().clear();
    },
  });
}
