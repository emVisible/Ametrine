import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useSearchParams } from "react-router";
import { personalAPI } from "../api/personal";
import { AmyRecords } from "../components/amy/AmyRecords";
import { AmyWorkbench } from "../components/amy/AmyWorkbench";
import { AmyWorkspace } from "../components/amy/AmyWorkspace";
import { EmptyState, PageHeader, Tabs } from "../components/ui";
import { SparkIcon } from "../components/icons";
import { useCurrentUser } from "../hooks/useAuth";
import { useToast } from "../hooks/useToast";
import { useI18n } from "../i18n/context";
import type { MsgKey } from "../i18n";
import {
  AMY_PRIMARY_TABS,
  parseAmyTab,
  type AmyTab,
} from "../utils/amy";

const TAB_LABEL_KEY: Record<AmyTab, MsgKey> = {
  workflow: "amy.tabWorkflow",
  memory: "amy.tabMemory",
  timeline: "amy.tabTimeline",
  lineage: "amy.tabLineage",
  workbench: "amy.tabWorkbench",
  system: "amy.tabSystem",
};

export default function AmyPage() {
  const { t } = useI18n();
  const { toast } = useToast();
  const queryClient = useQueryClient();
  const { data: user } = useCurrentUser();
  const [params, setParams] = useSearchParams();
  const tab = parseAmyTab(params.get("tab"));
  const setTab = (next: AmyTab) => {
    const nextParams = new URLSearchParams(params);
    if (next === "workflow") nextParams.delete("tab");
    else nextParams.set("tab", next);
    setParams(nextParams, { replace: true });
  };

  const bootstrap = useMutation({
    mutationFn: personalAPI.bootstrap,
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["currentUser"] });
    },
    onError: (error: Error) =>
      toast(t("personal.bootstrapFailed", { msg: error.message }), "error"),
  });

  const personal = user?.tenant_mode === "personal";
  if (!personal) {
    return (
      <div className="mx-auto w-full max-w-[72rem] px-4 py-6 md:px-8">
        <PageHeader title={t("amy.title")} description={t("amy.desc")} />
        <EmptyState
          icon={SparkIcon}
          title={t("personal.notPersonalTitle")}
          description={
            user && !user.tenant_id
              ? t("personal.bootstrapDesc")
              : t("personal.notPersonalDesc")
          }
          action={
            user && !user.tenant_id ? (
              <button
                type="button"
                className="a-btn a-btn-primary"
                disabled={bootstrap.isPending}
                onClick={() => bootstrap.mutate()}
              >
                {t("personal.bootstrap")}
              </button>
            ) : undefined
          }
        />
      </div>
    );
  }

  return (
    <div className="mx-auto flex h-full min-h-0 w-full max-w-7xl flex-col px-4 pb-4 pt-4 md:px-6">
      <div className="flex shrink-0 items-end gap-3 md:gap-5">
        <h1 className="shrink-0 pb-2 text-[--text-lg] font-semibold leading-none tracking-tight text-ink md:text-[--text-xl]">
          Amy
        </h1>
        <Tabs
          value={tab}
          onChange={setTab}
          ariaLabel={t("amy.tabsAria")}
          className="min-w-0 flex-1"
          items={AMY_PRIMARY_TABS.map((key) => ({
            key,
            label: t(TAB_LABEL_KEY[key]),
          }))}
          trailing={[{ key: "system", label: t(TAB_LABEL_KEY.system) }]}
        />
      </div>
      {/* 工作流保持挂载（隐藏时暂停轮询），切去记忆/时间线再回来不丢未确认草稿 */}
      <div
        className={`flex min-h-0 flex-1 flex-col overflow-y-auto pt-4 lg:overflow-hidden ${
          tab === "workflow" ? "" : "hidden"
        }`}
      >
        <AmyWorkspace active={tab === "workflow"} />
      </div>
      {tab === "workbench" ? (
        <div className="min-h-0 flex-1 overflow-y-auto pt-4">
          <AmyWorkbench />
        </div>
      ) : tab !== "workflow" ? (
        <div className="min-h-0 flex-1 overflow-y-auto pt-4">
          <AmyRecords tab={tab} />
        </div>
      ) : null}
    </div>
  );
}
