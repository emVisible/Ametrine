import { useEffect, useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router";
import { buildAPI } from "../../api/build";
import { paAPI, type PaAttentionRespond, type PaTaskSpec } from "../../api/pa";
import { PaWorkbenchView } from "../pa/PaWorkbenchView";
import { AttentionCard } from "../pa/AttentionCard";
import { TaskCreateDialog } from "../pa/TaskCreateDialog";
import { ProjectWorkbench } from "../pa/ProjectWorkbench";
import { PageHeader, Panel } from "../ui";
import { PlusIcon } from "../icons";
import { ErrorNotice } from "../chat";
import { useI18n } from "../../i18n/context";
import { useToast } from "../../hooks/useToast";

export function AmyWorkbench() {
  const { t } = useI18n();
  const { toast } = useToast();
  const queryClient = useQueryClient();
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [searchParams, setSearchParams] = useSearchParams();
  const projectId = searchParams.get("project_id") || "";
  const [createOpen, setCreateOpen] = useState(false);
  const [createGoal, setCreateGoal] = useState("");
  const [createTitle, setCreateTitle] = useState("");
  const [createProjectId, setCreateProjectId] = useState("");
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
  const projects = useQuery({
    queryKey: ["pa", "projects"],
    queryFn: paAPI.listProjects,
    refetchInterval: 5000,
  });
  const pendingAttention = useQuery({
    queryKey: ["pa", "attention", "pending", "workbench"],
    queryFn: () => paAPI.listAttention({ status: "pending", limit: 100 }),
    refetchInterval: 2500,
  });

  const invalidate = () => {
    queryClient.invalidateQueries({ queryKey: ["pa", "tasks"] });
    queryClient.invalidateQueries({ queryKey: ["pa", "task"] });
    queryClient.invalidateQueries({ queryKey: ["pa", "timeline"] });
    queryClient.invalidateQueries({ queryKey: ["pa", "health"] });
    queryClient.invalidateQueries({ queryKey: ["pa", "projects"] });
    queryClient.invalidateQueries({ queryKey: ["pa", "attention"] });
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
      setCreateTitle("");
      setCreateProjectId("");
      setDebouncedCreateGoal("");
      setSelectedId(task.id);
      invalidate();
    },
  });
  const respondAttention = useMutation({
    mutationFn: ({ id, body }: { id: string; body: Parameters<typeof paAPI.respondAttention>[1] }) =>
      paAPI.respondAttention(id, body),
    onSuccess: () => invalidate(),
    onError: (error: Error) =>
      toast(t("amy.taskFailed", { msg: error.message }), "error"),
  });
  const projectItems = projects.data?.items ?? [];
  const attentionItems = pendingAttention.data?.items ?? [];

  const openCreate = () => {
    createTask.reset();
    setCreateGoal("");
    setCreateTitle("");
    setCreateProjectId(projectId || "");
    setDebouncedCreateGoal("");
    setCreateOpen(true);
  };
  const openProjectTask = (text: string) => {
    createTask.reset();
    setCreateGoal(text);
    setCreateTitle(text.slice(0, 80));
    setCreateProjectId(projectId);
    setDebouncedCreateGoal(text.trim());
    setCreateOpen(true);
  };
  const closeCreate = () => {
    if (createTask.isPending) return;
    setCreateOpen(false);
    setCreateGoal("");
    setCreateTitle("");
    setCreateProjectId("");
    setDebouncedCreateGoal("");
  };

  const createDialog = (
    <TaskCreateDialog
      open={createOpen}
      projects={workspaces.data ?? []}
      projectsLoading={workspaces.isLoading}
      projectsError={workspaces.isError ? (workspaces.error as Error).message : null}
      busy={createTask.isPending}
      createError={createTask.error ? (createTask.error as Error).message : null}
      memoryItems={createMemoryItems}
      memoryLoading={createMemoryLoading}
      memoryError={createMemoryError}
      initialGoal={createGoal}
      initialTitle={createTitle}
      initialProjectId={createProjectId}
      onGoalChange={setCreateGoal}
      onClose={closeCreate}
      onSubmit={(spec) => createTask.mutate(spec)}
    />
  );

  if (projectId) {
    return (
      <div className="space-y-4">
        <ProjectWorkbench
          workspaceId={projectId}
          onBack={() => {
            const next = new URLSearchParams(searchParams);
            next.delete("project_id");
            setSearchParams(next, { replace: true });
          }}
          onNewTask={openProjectTask}
        />
        {createDialog}
      </div>
    );
  }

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
      <div className="grid gap-4 lg:grid-cols-2">
        <Panel
          title={t("amy.projectActivityTitle")}
          description={t("amy.projectActivityEmpty")}
          bodyClass="divide-y divide-line-subtle"
        >
          {projects.isError ? (
            <div className="px-4 py-4">
              <ErrorNotice
                message={(projects.error as Error).message}
                onRetry={() => void projects.refetch()}
              />
            </div>
          ) : projectItems.length === 0 ? (
            <p className="px-4 py-4 text-[11px] text-ink-subtle">
              {t("amy.projectActivityEmpty")}
            </p>
          ) : (
            projectItems.map((item) => (
              <div key={item.id} className="px-4 py-3">
                <div className="flex flex-wrap items-center gap-2">
                  <Link
                    to={`/dashboard/workbench?project_id=${encodeURIComponent(item.id)}`}
                    className="min-w-0 flex-1 truncate text-[--text-sm] font-medium text-ink hover:text-accent-ink hover:underline"
                  >
                    {item.name}
                  </Link>
                  {item.pending_attention_count > 0 && (
                    <span className="rounded-full bg-warning-soft px-2 py-0.5 text-[10px] font-medium text-warning">
                      {t("amy.projectPendingAttention", { n: item.pending_attention_count })}
                    </span>
                  )}
                  <Link
                    to={`/dashboard/workbench?project_id=${encodeURIComponent(item.id)}`}
                    className="text-[10px] text-accent-ink hover:underline"
                  >
                    {t("pa.projectOpenWorkbench")}
                  </Link>
                  <Link
                    to={`/amy?project_id=${encodeURIComponent(item.id)}`}
                    className="text-[10px] text-accent-ink hover:underline"
                  >
                    {t("amy.projectAskAmy")}
                  </Link>
                  {item.latest_checkpoint?.session_id && (
                    <Link
                      to={`/build/${item.latest_checkpoint.session_id}`}
                      className="text-[10px] text-accent-ink hover:underline"
                    >
                      {t("amy.projectOpenBuild")}
                    </Link>
                  )}
                </div>
                <p className="mt-0.5 text-[11px] text-ink-muted">
                  {item.state.focus || t("amy.projectNoFocus")}
                </p>
                {item.latest_checkpoint ? (
                  <div className="mt-1 rounded-[--radius-md] border border-line-subtle bg-surface-sunken px-2.5 py-1.5 text-[11px] text-ink-muted">
                    <span className="mr-1.5 text-[10px] text-ink-subtle">
                      {t("amy.projectLatestCheckpoint")}
                    </span>
                    {item.latest_checkpoint.summary}
                    {item.latest_checkpoint.changed_files.length > 0 && (
                      <span className="ml-1.5 font-mono text-[10px] text-ink-subtle">
                        {item.latest_checkpoint.changed_files.slice(0, 4).join(" · ")}
                      </span>
                    )}
                  </div>
                ) : (
                  <p className="mt-1 text-[10px] text-ink-subtle">
                    {t("amy.projectNoCheckpoint")}
                  </p>
                )}
              </div>
            ))
          )}
        </Panel>
        <Panel
          title={t("amy.projectAttentionTitle")}
          description={t("amy.projectAttentionEmpty")}
          bodyClass="space-y-2.5 px-4 py-3"
        >
          {pendingAttention.isError ? (
            <ErrorNotice
              message={(pendingAttention.error as Error).message}
              onRetry={() => void pendingAttention.refetch()}
            />
          ) : attentionItems.length === 0 ? (
            <p className="text-[11px] text-ink-subtle">{t("amy.projectAttentionEmpty")}</p>
          ) : (
            attentionItems.map((item) => (
              <AttentionCard
                key={item.id}
                attention={item}
                busy={respondAttention.isPending}
                onRespond={(body) => respondAttention.mutate({ id: item.id, body })}
              />
            ))
          )}
        </Panel>
      </div>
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
      {createDialog}
    </div>
  );
}
