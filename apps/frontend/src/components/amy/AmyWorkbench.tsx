import { useEffect, useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { buildAPI } from "../../api/build";
import { paAPI, type PaAttentionRespond, type PaTaskSpec } from "../../api/pa";
import { PaWorkbenchView } from "../pa/PaWorkbenchView";
import { TaskCreateDialog } from "../pa/TaskCreateDialog";
import { PageHeader } from "../ui";
import { PlusIcon } from "../icons";
import { ErrorNotice } from "../chat";
import { useI18n } from "../../i18n/context";
import { useToast } from "../../hooks/useToast";

export function AmyWorkbench() {
  const { t } = useI18n();
  const { toast } = useToast();
  const queryClient = useQueryClient();
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [createOpen, setCreateOpen] = useState(false);
  const [createGoal, setCreateGoal] = useState("");
  const [debouncedCreateGoal, setDebouncedCreateGoal] = useState("");

  const tasks = useQuery({
    // limit 进 key：与工作流的 50 条分开缓存，避免同 key 不同参数互相覆盖
    queryKey: ["pa", "tasks", 100],
    queryFn: () => paAPI.listTasks({ limit: 100 }),
    refetchInterval: 2500,
  });
  const health = useQuery({
    queryKey: ["pa", "health"],
    queryFn: paAPI.health,
    refetchInterval: 10_000,
  });
  const items = useMemo(() => tasks.data?.items ?? [], [tasks.data]);
  const activeId = selectedId ?? items[0]?.id ?? null;
  const detail = useQuery({
    queryKey: ["pa", "task", activeId],
    queryFn: () => paAPI.getTask(activeId!),
    enabled: !!activeId,
    refetchInterval: 2500,
  });
  const timeline = useQuery({
    queryKey: ["pa", "timeline", activeId],
    queryFn: () => paAPI.timeline(activeId!, { limit: 100 }),
    enabled: !!activeId,
    refetchInterval: 2500,
  });

  const invalidate = () => {
    queryClient.invalidateQueries({ queryKey: ["pa", "tasks"] });
    queryClient.invalidateQueries({ queryKey: ["pa", "task"] });
    queryClient.invalidateQueries({ queryKey: ["pa", "timeline"] });
    queryClient.invalidateQueries({ queryKey: ["pa", "health"] });
  };
  const control = useMutation({
    mutationFn: ({
      id,
      action,
      meta,
    }: {
      id: string;
      action: "continue" | "retry" | "stop" | "done";
      meta?: Record<string, unknown>;
    }) => paAPI.controlTask(id, { action, meta }),
    onSuccess: () => invalidate(),
    onError: (error: Error) =>
      toast(t("amy.taskFailed", { msg: error.message }), "error"),
  });
  const respond = useMutation({
    mutationFn: ({ id, body }: { id: string; body: PaAttentionRespond }) =>
      paAPI.respondAttention(id, body),
    onSuccess: () => invalidate(),
    onError: (error: Error) =>
      toast(t("amy.taskFailed", { msg: error.message }), "error"),
  });
  const workspaces = useQuery({
    queryKey: ["build", "workspaces"],
    queryFn: buildAPI.workspaces,
    enabled: createOpen,
    staleTime: 30_000,
  });
  useEffect(() => {
    if (!createOpen) return;
    const timer = window.setTimeout(
      () => setDebouncedCreateGoal(createGoal.trim()),
      300,
    );
    return () => window.clearTimeout(timer);
  }, [createGoal, createOpen]);
  const createGoalTrimmed = createGoal.trim();
  const memoryReady =
    createOpen &&
    createGoalTrimmed.length >= 4 &&
    debouncedCreateGoal === createGoalTrimmed;
  const memoryRecall = useQuery({
    queryKey: ["pa", "memory-recall", debouncedCreateGoal],
    queryFn: () => paAPI.recallMemory(debouncedCreateGoal, 5),
    enabled: createOpen && debouncedCreateGoal.length >= 4,
    staleTime: 30_000,
    retry: false,
  });
  const createMemoryItems = memoryReady ? memoryRecall.data?.items ?? [] : [];
  const createMemoryLoading =
    createOpen &&
    createGoalTrimmed.length >= 4 &&
    (!memoryReady || memoryRecall.isFetching);
  const createMemoryError =
    memoryReady && memoryRecall.isError
      ? (memoryRecall.error as Error).message
      : null;
  const createTask = useMutation({
    mutationFn: (spec: PaTaskSpec) => paAPI.createTask(spec),
    onSuccess: (task) => {
      setCreateOpen(false);
      setCreateGoal("");
      setDebouncedCreateGoal("");
      setSelectedId(task.id);
      invalidate();
    },
  });

  const openCreate = () => {
    createTask.reset();
    setCreateGoal("");
    setDebouncedCreateGoal("");
    setCreateOpen(true);
  };

  return (
    <div className="space-y-4">
      <PageHeader
        title={t("page.workbench")}
        description={t("amy.workbenchDesc")}
        actions={
          <button
            type="button"
            className="a-btn a-btn-primary"
            onClick={openCreate}
          >
            <PlusIcon className="h-4 w-4" />
            {t("workbench.createButton")}
          </button>
        }
      />
      {tasks.isError && (
        <ErrorNotice
          message={(tasks.error as Error).message}
          onRetry={() => tasks.refetch()}
        />
      )}
      {detail.isError && (
        <ErrorNotice message={(detail.error as Error).message} />
      )}
      <PaWorkbenchView
        tasks={items}
        health={health.data}
        selected={detail.data ?? items.find((item) => item.id === activeId) ?? null}
        events={timeline.data?.events ?? detail.data?.events ?? []}
        busy={control.isPending || respond.isPending}
        onSelect={(id) => setSelectedId(id)}
        onControl={(id, action, meta) => control.mutate({ id, action, meta })}
        onRespond={(id, body) => respond.mutate({ id, body })}
      />
      <TaskCreateDialog
        open={createOpen}
        projects={workspaces.data ?? []}
        projectsLoading={workspaces.isLoading}
        projectsError={
          workspaces.isError ? (workspaces.error as Error).message : null
        }
        busy={createTask.isPending}
        createError={
          createTask.error ? (createTask.error as Error).message : null
        }
        memoryItems={createMemoryItems}
        memoryLoading={createMemoryLoading}
        memoryError={createMemoryError}
        onGoalChange={setCreateGoal}
        onClose={() => {
          if (!createTask.isPending) {
            setCreateOpen(false);
            setCreateGoal("");
            setDebouncedCreateGoal("");
          }
        }}
        onSubmit={(spec) => createTask.mutate(spec)}
      />
    </div>
  );
}
