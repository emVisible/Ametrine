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
  MobileMemoryRememberBody,
  MobileProjectMessageBody,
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

export function useProjectsQuery() {
  const api = useAmyApi();
  return useQuery({
    queryKey: ["amy", "projects"],
    queryFn: () => guard(api!.projects()),
    enabled: !!api,
    retry: false,
    refetchInterval: 6000,
    refetchIntervalInBackground: false,
  });
}

export function useProjectQuery(projectId: string | undefined) {
  const api = useAmyApi();
  return useQuery({
    queryKey: ["amy", "project", projectId ?? ""],
    queryFn: () => guard(api!.project(projectId!)),
    enabled: !!api && !!projectId,
    retry: false,
    refetchInterval: 5000,
    refetchIntervalInBackground: false,
  });
}

export function useProjectCheckpointsQuery(
  projectId: string | undefined,
  sessionId: string | undefined,
) {
  const api = useAmyApi();
  return useQuery({
    queryKey: ["amy", "project-checkpoints", projectId ?? "", sessionId ?? ""],
    queryFn: () => guard(api!.projectCheckpoints(projectId!, sessionId!, 20, 0)),
    enabled: !!api && !!projectId && !!sessionId,
    retry: false,
  });
}

export function useSendProjectMessage(projectId: string | undefined) {
  const api = useAmyApi();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (body: MobileProjectMessageBody) =>
      guard(api!.sendProjectMessage(projectId!, body)),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["amy", "project", projectId ?? ""] });
      void queryClient.invalidateQueries({ queryKey: ["amy", "projects"] });
    },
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

function useMemoryInvalidate() {
  const queryClient = useQueryClient();
  return () => {
    void queryClient.invalidateQueries({ queryKey: ["amy", "memory"] });
    void queryClient.invalidateQueries({ queryKey: ["amy", "inbox"] });
  };
}

export function useMemoryCompanionsQuery() {
  const api = useAmyApi();
  return useQuery({
    queryKey: ["amy", "memory", "companions"],
    queryFn: () => guard(api!.memoryCompanions()),
    enabled: !!api,
    retry: false,
    staleTime: 60_000,
  });
}

export function useMemoryDigestQuery(companion: string) {
  const api = useAmyApi();
  return useQuery({
    queryKey: ["amy", "memory", "digest", companion],
    queryFn: () => guard(api!.memoryDigest(companion)),
    enabled: !!api,
    retry: false,
  });
}

export function useMemoryTimelineQuery(companion: string) {
  const api = useAmyApi();
  return useQuery({
    queryKey: ["amy", "memory", "timeline", companion],
    queryFn: () => guard(api!.memoryTimeline(companion, 100)),
    enabled: !!api,
    retry: false,
  });
}

export function useMemoryItemsQuery(params: {
  status?: string;
  space?: string;
  memory_type?: string;
  q?: string;
  limit?: number;
  offset?: number;
}) {
  const api = useAmyApi();
  const key = JSON.stringify(params);
  return useQuery({
    queryKey: ["amy", "memory", "items", key],
    queryFn: () => guard(api!.memoryItems(params)),
    enabled: !!api,
    retry: false,
  });
}

export function useMemoryConflictsQuery() {
  const api = useAmyApi();
  return useQuery({
    queryKey: ["amy", "memory", "conflicts"],
    queryFn: () => guard(api!.memoryConflicts()),
    enabled: !!api,
    retry: false,
  });
}

export function useMemoryActions() {
  const api = useAmyApi();
  const invalidate = useMemoryInvalidate();
  const remember = useMutation({
    mutationFn: (body: MobileMemoryRememberBody) => guard(api!.rememberMemory(body)),
    onSuccess: invalidate,
  });
  const accept = useMutation({
    mutationFn: (id: string) => guard(api!.acceptMemoryCandidate(id)),
    onSuccess: invalidate,
  });
  const reject = useMutation({
    mutationFn: (id: string) => guard(api!.rejectMemoryCandidate(id)),
    onSuccess: invalidate,
  });
  const resolve = useMutation({
    mutationFn: (vars: { id: string; action: string; note?: string }) =>
      guard(api!.resolveMemoryConflict(vars.id, vars.action, vars.note ?? "")),
    onSuccess: invalidate,
  });
  const feedback = useMutation({
    mutationFn: (vars: { id: string; signal: "helpful" | "stale" | "wrong" | "corrected" }) =>
      guard(api!.memoryFeedback(vars.id, vars.signal)),
    onSuccess: invalidate,
  });
  const withhold = useMutation({
    mutationFn: (id: string) => guard(api!.withholdMemory(id)),
    onSuccess: invalidate,
  });
  const restore = useMutation({
    mutationFn: (id: string) => guard(api!.restoreWithheldMemory(id)),
    onSuccess: invalidate,
  });
  const forget = useMutation({
    mutationFn: (id: string) => guard(api!.forgetMemory(id)),
    onSuccess: invalidate,
  });
  const erase = useMutation({
    mutationFn: (id: string) => guard(api!.eraseMemory(id)),
    onSuccess: invalidate,
  });
  return { remember, accept, reject, resolve, feedback, withhold, restore, forget, erase };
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
