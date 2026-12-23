import {
  useMutation,
  useQuery,
  useQueryClient,
  type UseQueryOptions,
} from "@tanstack/react-query";
import { useMemo } from "react";
import {
  AmyUnauthorizedError,
  createAmyApi,
  type AmyApi,
} from "../api/client";
import type {
  MobileAttentionRespondBody,
  MobileControlBody,
  MobileDispatchBody,
} from "../api/contracts";
import { useSession } from "../session/store";

export function useAmyApi(): AmyApi | null {
  const baseUrl = useSession((state) => state.baseUrl);
  const token = useSession((state) => state.token);
  return useMemo(
    () => (baseUrl && token ? createAmyApi(baseUrl, token) : null),
    [baseUrl, token],
  );
}

async function guard<T>(promise: Promise<T>): Promise<T> {
  try {
    return await promise;
  } catch (error) {
    if (error instanceof AmyUnauthorizedError) {
      await useSession.getState().clearSession();
    }
    throw error;
  }
}

export function useMeQuery() {
  const api = useAmyApi();
  return useQuery({
    queryKey: ["amy", "me"],
    queryFn: () => guard(api!.me()),
    enabled: !!api,
    retry: false,
    staleTime: 30_000,
  });
}

export function useConfigQuery() {
  const api = useAmyApi();
  return useQuery({
    queryKey: ["amy", "config"],
    queryFn: () => guard(api!.config()),
    enabled: !!api,
    retry: false,
    staleTime: 60_000,
  });
}

export function useInboxQuery(
  options?: Partial<UseQueryOptions<Awaited<ReturnType<AmyApi["inbox"]>>>>,
) {
  const api = useAmyApi();
  return useQuery({
    queryKey: ["amy", "inbox"],
    queryFn: () => guard(api!.inbox()),
    enabled: !!api,
    retry: false,
    refetchInterval: 4000,
    refetchIntervalInBackground: false,
    staleTime: 1000,
    ...options,
  });
}

export function useTasksQuery() {
  const api = useAmyApi();
  return useQuery({
    queryKey: ["amy", "tasks"],
    queryFn: () => guard(api!.tasks()),
    enabled: !!api,
    retry: false,
    refetchInterval: 4000,
    refetchIntervalInBackground: false,
    staleTime: 1000,
  });
}

export function useTaskQuery(taskId: string | undefined) {
  const api = useAmyApi();
  return useQuery({
    queryKey: ["amy", "task", taskId ?? ""],
    queryFn: () => guard(api!.task(taskId!)),
    enabled: !!api && !!taskId,
    retry: false,
    refetchInterval: 4000,
    refetchIntervalInBackground: false,
    staleTime: 1000,
  });
}

export function useRespondAttention() {
  const api = useAmyApi();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (vars: { attentionId: string; body: MobileAttentionRespondBody }) =>
      guard(api!.respondAttention(vars.attentionId, vars.body)),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["amy", "inbox"] });
      void queryClient.invalidateQueries({ queryKey: ["amy", "tasks"] });
      void queryClient.invalidateQueries({ queryKey: ["amy", "task"] });
    },
  });
}

export function useControlTask() {
  const api = useAmyApi();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (vars: { taskId: string; body: MobileControlBody }) =>
      guard(api!.controlTask(vars.taskId, vars.body)),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["amy", "inbox"] });
      void queryClient.invalidateQueries({ queryKey: ["amy", "tasks"] });
      void queryClient.invalidateQueries({ queryKey: ["amy", "task"] });
    },
  });
}

export function useTaskArtifactsQuery(taskId?: string | null) {
  const api = useAmyApi();
  return useQuery({
    queryKey: ["amy", "task-artifacts", taskId ?? ""],
    queryFn: () => guard(api!.taskArtifacts(taskId!)),
    enabled: !!api && !!taskId,
    retry: false,
  });
}

export function useArtifactContentQuery(
  taskId?: string | null,
  artifactId?: string | null,
) {
  const api = useAmyApi();
  return useQuery({
    queryKey: ["amy", "artifact-content", taskId ?? "", artifactId ?? ""],
    queryFn: () => guard(api!.artifactContent(taskId!, artifactId!)),
    enabled: !!api && !!taskId && !!artifactId,
    retry: false,
  });
}

export function useDispatchOptionsQuery() {
  const api = useAmyApi();
  return useQuery({
    queryKey: ["amy", "dispatch-options"],
    queryFn: () => guard(api!.dispatchOptions()),
    enabled: !!api,
    retry: false,
    staleTime: 60_000,
  });
}

export function useMemoryRecallQuery(query: string) {
  const api = useAmyApi();
  return useQuery({
    queryKey: ["amy", "memory-recall", query],
    queryFn: () => guard(api!.memoryRecall(query, 5)),
    enabled: !!api && query.trim().length >= 4,
    retry: false,
    staleTime: 30_000,
  });
}

export function useDispatchTask() {
  const api = useAmyApi();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (body: MobileDispatchBody) => guard(api!.dispatchTask(body)),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["amy", "inbox"] });
      void queryClient.invalidateQueries({ queryKey: ["amy", "tasks"] });
    },
  });
}

export function useLogoutDevice() {
  const api = useAmyApi();
  return useMutation({
    mutationFn: async () => {
      const result = await api!.logout();
      await useSession.getState().clearSession();
      return result;
    },
  });
}
