import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router";
import { personalAPI } from "../api/personal";
import { IslaRecords } from "../components/isla/IslaRecords";
import { IslaWorkspace } from "../components/isla/IslaWorkspace";
import { EmptyState, PageHeader, Tabs } from "../components/ui";
import { LayersIcon, SparkIcon } from "../components/icons";
import { useCurrentUser } from "../hooks/useAuth";
import { useToast } from "../hooks/useToast";
import { useI18n } from "../i18n/context";
import type { MsgKey } from "../i18n";
import { ISLA_TABS, parseIslaTab, type IslaTab } from "../utils/isla";

const TAB_LABEL_KEY: Record<IslaTab, MsgKey> = {
  workflow: "isla.tabWorkflow",
  memory: "isla.tabMemory",
  timeline: "isla.tabTimeline",
  lineage: "isla.tabLineage",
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

  return (
    <div className="mx-auto flex min-h-full w-full max-w-7xl flex-col px-4 py-5 md:px-6">
      <PageHeader
        title={t("isla.title")}
        description={t("isla.desc")}
        actions={
          <Link
            to="/build/workbench"
            className="a-btn a-btn-ghost !py-1 text-[11px]"
          >
            <LayersIcon className="h-3.5 w-3.5" />
            {t("isla.workbenchLink")}
          </Link>
        }
      />
      <Tabs
        value={tab}
        onChange={setTab}
        ariaLabel={t("isla.tabsAria")}
        items={ISLA_TABS.map((key) => ({
          key,
          label: t(TAB_LABEL_KEY[key]),
        }))}
      />
      {tab === "workflow" ? <IslaWorkspace /> : <IslaRecords tab={tab} />}
    </div>
  );
}
