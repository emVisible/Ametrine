import { useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "react-router";
import { paAPI, type PaAttentionRespond } from "../../api/pa";
import { PaWorkbenchView } from "../pa/PaWorkbenchView";
import { AttentionCard } from "../pa/AttentionCard";
import { PageHeader, Panel } from "../ui";
import { PlusIcon } from "../icons";
import { ErrorNotice } from "../chat";
import { useI18n } from "../../i18n/context";
import { useToast } from "../../hooks/useToast";

export function AmyWorkbench() {
  const { t } = useI18n();
  const { toast } = useToast();
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const [selectedId, setSelectedId] = useState<string | null>(null);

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
    queryClient.invalidateQueries({ queryKey: ["pa", "attention"] });
  };
  const control = useMutation({
    mutationFn: ({
      id,
      action,
      meta,
    }: {
      id: string;
      action: "start" | "continue" | "retry" | "stop" | "done";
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
  const respondAttention = useMutation({
    mutationFn: ({ id, body }: { id: string; body: Parameters<typeof paAPI.respondAttention>[1] }) =>
      paAPI.respondAttention(id, body),
    onSuccess: () => invalidate(),
    onError: (error: Error) =>
      toast(t("amy.taskFailed", { msg: error.message }), "error"),
  });
  const attentionItems = pendingAttention.data?.items ?? [];

  const openCreate = () => {
    navigate("/amy?thread=new");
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
    </div>
  );
}
