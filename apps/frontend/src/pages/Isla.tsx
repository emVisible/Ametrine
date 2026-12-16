import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { buildAPI } from "../api/build";
import {
  paAPI,
  type PaAttention,
  type PaAttentionRespond,
  type PaTaskSpec,
} from "../api/pa";
import { AttentionCard } from "../components/pa/AttentionCard";
import { PaHealthBanner } from "../components/pa/PaHealthBanner";
import { ProactiveCandidateCard } from "../components/pa/ProactiveCandidateCard";
import { TaskCard } from "../components/pa/TaskCard";
import { TaskSpecCard } from "../components/pa/TaskSpecCard";
import { ErrorNotice } from "../components/chat";
import { PageHeader, Panel } from "../components/ui";import { useI18n } from "../i18n/context";
import { useToast } from "../hooks/useToast";

export default function IslaPage() {
  const { t } = useI18n();
  const { toast } = useToast();
  const queryClient = useQueryClient();
  const [input, setInput] = useState("");
  const [draft, setDraft] = useState<{
    message: string;
    spec: PaTaskSpec;
  } | null>(null);

  const tasks = useQuery({
    queryKey: ["pa", "tasks"],
    queryFn: () => paAPI.listTasks({ limit: 50 }),
    refetchInterval: 2500,
  });
  const pendingAttention = useQuery({
    queryKey: ["pa", "attention", "pending"],
    queryFn: () => paAPI.listAttention({ status: "pending", limit: 100 }),
    refetchInterval: 2000,
  });
  const workspaces = useQuery({
    queryKey: ["build", "workspaces"],
    queryFn: buildAPI.workspaces,
    staleTime: 30_000,
  });
  const health = useQuery({
    queryKey: ["pa", "health"],
    queryFn: paAPI.health,
    refetchInterval: 10_000,
  });
  const candidates = useQuery({
    queryKey: ["pa", "candidates"],
    queryFn: () => paAPI.listTriggers({ status: "inbox", limit: 50 }),
    refetchInterval: 4000,
  });

  const invalidate = () => {
    queryClient.invalidateQueries({ queryKey: ["pa", "tasks"] });
    queryClient.invalidateQueries({ queryKey: ["pa", "attention"] });
    queryClient.invalidateQueries({ queryKey: ["pa", "candidates"] });
    queryClient.invalidateQueries({ queryKey: ["pa", "health"] });
  };

  const propose = useMutation({
    mutationFn: (message: string) => paAPI.proposeTask({ message }),
    onSuccess: (result, message) => {
      setDraft({ message, spec: result.spec });
      setInput("");
    },
    onError: (error: Error) => toast(t("isla.taskFailed", { msg: error.message }), "error"),
  });

  const createTask = useMutation({
    mutationFn: (spec: PaTaskSpec) => paAPI.createTask(spec),
    onSuccess: () => {
      setDraft(null);
      invalidate();
    },
    onError: (error: Error) => toast(t("isla.taskFailed", { msg: error.message }), "error"),
  });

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

  const candidateAction = useMutation({
    mutationFn: ({
      id,
      action,
    }: {
      id: string;
      action: "dispatch" | "dismiss" | "observe" | "stop";
    }) => paAPI.triggerAction(id, action),
    onSuccess: () => invalidate(),
    onError: (error: Error) => toast(t("isla.taskFailed", { msg: error.message }), "error"),
  });

  const items = tasks.data?.items ?? [];
  const attentionItems: PaAttention[] = pendingAttention.data?.items ?? [];
  const candidateItems = candidates.data?.items ?? [];
  const projects = (workspaces.data ?? []).map((item) => ({
    id: item.id,
    name: item.name,
    root_path: item.root_path,
  }));

  const submitMessage = () => {
    const message = input.trim();
    if (!message || propose.isPending) return;
    propose.mutate(message);
  };

  return (
    <div className="mx-auto w-full max-w-5xl px-4 py-5 md:px-6">
      <PageHeader title={t("isla.title")} description={t("isla.desc")} />

      <div className="space-y-5">
        {health.data && <PaHealthBanner items={health.data.items} />}
        <Panel>
          <div className="space-y-3 p-3.5">
            <textarea
              className="a-input min-h-[4.5rem]"
              placeholder={t("isla.placeholder")}
              value={input}
              onChange={(event) => setInput(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) {
                  event.preventDefault();
                  submitMessage();
                }
              }}
            />
            <div className="flex justify-end">
              <button
                type="button"
                className="a-btn a-btn-primary !py-1 text-[11px]"
                disabled={!input.trim() || propose.isPending || createTask.isPending}
                onClick={submitMessage}
              >
                {propose.isPending ? t("isla.proposing") : t("isla.dispatch")}
              </button>
            </div>
            {propose.isError && (
              <ErrorNotice message={(propose.error as Error).message} />
            )}
            {draft && (
              <div className="space-y-2">
                <p className="whitespace-pre-wrap rounded-[--radius-lg] border-l-2 border-accent bg-surface-sunken px-3.5 py-2.5 text-[--text-sm] text-ink">
                  {draft.message}
                </p>
                <TaskSpecCard
                  spec={draft.spec}
                  projects={projects}
                  busy={createTask.isPending}
                  onCancel={() => setDraft(null)}
                  onConfirm={(spec) => createTask.mutate(spec)}
                />
              </div>
            )}
          </div>
        </Panel>

        <section>
          <div className="mb-2 flex items-center gap-2">
            <h2 className="a-section-title">{t("isla.attentionTitle")}</h2>
            <span className="a-badge border-line bg-surface text-ink-muted tnum">
              {attentionItems.length}
            </span>
          </div>
          {attentionItems.length === 0 ? (
            <p className="text-[11px] text-ink-subtle">{t("isla.attentionEmpty")}</p>
          ) : (
            <div className="space-y-2.5">
              {attentionItems.map((item) => (
                <AttentionCard
                  key={item.id}
                  attention={item}
                  busy={respond.isPending}
                  onRespond={(body) =>
                    respond.mutate({ id: item.id, body })
                  }
                />
              ))}
            </div>
          )}
        </section>

        <section>
          <div className="mb-2 flex items-center gap-2">
            <h2 className="a-section-title">{t("isla.candidatesTitle")}</h2>
            <span className="a-badge border-line bg-surface text-ink-muted tnum">
              {candidateItems.length}
            </span>
          </div>
          {candidateItems.length === 0 ? (
            <p className="text-[11px] text-ink-subtle">{t("isla.candidatesEmpty")}</p>
          ) : (
            <div className="space-y-2.5">
              {candidateItems.map((candidate) => (
                <ProactiveCandidateCard
                  key={candidate.id}
                  trigger={candidate}
                  busy={candidateAction.isPending}
                  onAction={(action) =>
                    candidateAction.mutate({ id: candidate.id, action })
                  }
                />
              ))}
            </div>
          )}
        </section>

        <section>
          <div className="mb-2 flex items-center gap-2">
            <h2 className="a-section-title">{t("isla.tasksTitle")}</h2>
            <span className="a-badge border-line bg-surface text-ink-muted tnum">
              {tasks.data?.total ?? 0}
            </span>
          </div>
          {tasks.isLoading ? (
            <p className="text-[11px] text-ink-subtle">{t("common.loading")}</p>
          ) : tasks.isError ? (
            <ErrorNotice message={(tasks.error as Error).message} />
          ) : items.length === 0 ? (
            <p className="text-[11px] text-ink-subtle">{t("isla.tasksEmpty")}</p>
          ) : (
            <div className="space-y-2.5">
              {items.map((task) => (
                <TaskCard
                  key={task.id}
                  task={{
                    ...task,
                    stage: task.stage,
                    stage_detail:
                      task.stage_detail ||
                      (task.stage === "needs_you" && task.pending_attention
                        ? task.pending_attention.kind
                        : ""),
                  }}
                  busy={control.isPending}
                  onControl={(action) =>
                    control.mutate({ id: task.id, action })
                  }
                />
              ))}
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
