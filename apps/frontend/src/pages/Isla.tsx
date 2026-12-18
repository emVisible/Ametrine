import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useSearchParams } from "react-router";
import { personalAPI } from "../api/personal";
import { IslaRecords } from "../components/isla/IslaRecords";
import { IslaWorkbench } from "../components/isla/IslaWorkbench";
import { IslaWorkspace } from "../components/isla/IslaWorkspace";
import { IslaWorkspace as IslaWorkspaceLegacy } from "../components/isla/IslaWorkspaceLegacy";
import { isIslaUnifiedEntryEnabled, setIslaUnifiedEntryEnabled } from "../utils/islaFeature";
import { EmptyState, PageHeader, Tabs } from "../components/ui";
import { SparkIcon } from "../components/icons";
import { useCurrentUser } from "../hooks/useAuth";
import { useToast } from "../hooks/useToast";
import { useI18n } from "../i18n/context";
import type { MsgKey } from "../i18n";
import {
  ISLA_PRIMARY_TABS,
  parseIslaTab,
  type IslaTab,
} from "../utils/isla";

const TAB_LABEL_KEY: Record<IslaTab, MsgKey> = {
  workflow: "isla.tabWorkflow",
  memory: "isla.tabMemory",
  timeline: "isla.tabTimeline",
  lineage: "isla.tabLineage",
  workbench: "isla.tabWorkbench",
  system: "isla.tabSystem",
};

export default function IslaPage() {
  const { t } = useI18n();
  const { toast } = useToast();
  const queryClient = useQueryClient();
  const { data: user } = useCurrentUser();
  const [params, setParams] = useSearchParams();
  const tab = parseIslaTab(params.get("tab"));
  const setTab = (next: IslaTab) => {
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
        <PageHeader title={t("isla.title")} description={t("isla.desc")} />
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

  const unified = isIslaUnifiedEntryEnabled();
  return (
    <div className="mx-auto flex h-full min-h-0 w-full max-w-7xl flex-col px-4 pb-4 pt-4 md:px-6">
      <div className="flex shrink-0 items-end gap-3 md:gap-5">
        <h1 className="shrink-0 pb-2 text-[--text-lg] font-semibold leading-none tracking-tight text-ink md:text-[--text-xl]">
          Isla
        </h1>
        <Tabs
          value={tab}
          onChange={setTab}
          ariaLabel={t("isla.tabsAria")}
          className="min-w-0 flex-1"
          items={ISLA_PRIMARY_TABS.map((key) => ({
            key,
            label: t(TAB_LABEL_KEY[key]),
          }))}
          trailing={[{ key: "system", label: t(TAB_LABEL_KEY.system) }]}
        />
      </div>
      {/* 工作流保持挂载（隐藏时暂停轮询），切去记忆/时间线再回来不丢未确认草稿 */}
      <div
        className={`flex min-h-0 flex-1 flex-col pt-4 ${
          unified ? "overflow-y-auto lg:overflow-hidden" : "overflow-y-auto"
        } ${tab === "workflow" ? "" : "hidden"}`}
      >
        {unified ? (
          <IslaWorkspace active={tab === "workflow"} />
        ) : (
          <div className="space-y-3">
            <div className="a-card flex flex-wrap items-center gap-2 px-3.5 py-2.5 text-[11px] text-ink-muted">
              <span className="min-w-0 flex-1">{t("isla.tryUnifiedHint")}</span>
              <button
                type="button"
                className="a-btn a-btn-outline !py-1 text-[11px]"
                onClick={() => {
                  setIslaUnifiedEntryEnabled(true);
                  window.location.reload();
                }}
              >
                {t("isla.enableUnified")}
              </button>
            </div>
            <IslaWorkspaceLegacy active={tab === "workflow"} />
          </div>
        )}
      </div>
      {tab === "workbench" ? (
        <div className="min-h-0 flex-1 overflow-y-auto pt-4">
          <IslaWorkbench />
        </div>
      ) : tab !== "workflow" ? (
        <div className="min-h-0 flex-1 overflow-y-auto pt-4">
          <IslaRecords tab={tab} />
        </div>
      ) : null}
    </div>
  );
}
