import { useMemo, useState } from "react";
import { Link } from "react-router";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  paAPI,
  type PaAttentionRespond,
} from "../api/pa";
import { PaWorkbenchView } from "../components/pa/PaWorkbenchView";
import { ErrorNotice } from "../components/chat";
import { PageHeader } from "../components/ui";
import { useI18n } from "../i18n/context";
import { useToast } from "../hooks/useToast";

export default function BuildWorkbenchPage() {
  const { t } = useI18n();
  const { toast } = useToast();
  const queryClient = useQueryClient();
  const [selectedId, setSelectedId] = useState<string | null>(null);

  const tasks = useQuery({
    queryKey: ["pa", "tasks"],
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
    }: {
      id: string;
      action: "continue" | "retry" | "stop" | "done";
    }) => paAPI.controlTask(id, { action }),
    onSuccess: () => invalidate(),
    onError: (error: Error) => toast(t("isla.taskFailed", { msg: error.message }), "error"),
  });
  const respond = useMutation({
    mutationFn: ({ id, body }: { id: string; body: PaAttentionRespond }) =>
      paAPI.respondAttention(id, body),
    onSuccess: () => invalidate(),
    onError: (error: Error) => toast(t("isla.taskFailed", { msg: error.message }), "error"),
  });

  return (
    <div className="mx-auto w-full max-w-7xl px-4 py-5 md:px-6">
      <PageHeader
        title={t("isla.workbenchTitle")}
        description={t("isla.workbenchDesc")}
        actions={
          <Link to="/build" className="a-btn a-btn-ghost !py-1 text-[11px]">
            {t("isla.backToBuild")}
          </Link>
        }
      />
      {tasks.isError && <ErrorNotice message={(tasks.error as Error).message} />}
      {detail.isError && <ErrorNotice message={(detail.error as Error).message} />}
      <PaWorkbenchView
        tasks={items}
        health={health.data}
        selected={detail.data ?? items.find((item) => item.id === activeId) ?? null}
        events={timeline.data?.events ?? detail.data?.events ?? []}
        busy={control.isPending || respond.isPending}
        onSelect={(id) => setSelectedId(id)}
        onControl={(id, action) => control.mutate({ id, action })}
        onRespond={(id, body) => respond.mutate({ id, body })}
      />
    </div>
  );
}
