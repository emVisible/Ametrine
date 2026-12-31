import { useEffect, useRef, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Navigate, useNavigate, useSearchParams } from "react-router";
import type { BuildWorkspace } from "../api/build";
import { personalAPI } from "../api/personal";
import { AmyRecords } from "../components/amy/AmyRecords";
import { AmyWorkspace } from "../components/amy/AmyWorkspace";
import { ProjectWorkbench } from "../components/pa/ProjectWorkbench";
import { WorkspaceSwitcher } from "../components/WorkspaceSwitcher";
import { WorkspaceSettingsDialog } from "../components/workspace/WorkspaceSettingsDialog";
import { ProjectStatePanel } from "../components/pa/ProjectStatePanel";
import { useWorkspace } from "../workspace/useWorkspace";
import { pageFrame } from "../components/layout";
import { EmptyState, PageHeader, Tabs } from "../components/ui";
import { SparkIcon } from "../components/icons";
import { useCurrentUser } from "../hooks/useAuth";
import { useToast } from "../hooks/useToast";
import { useI18n } from "../i18n/context";
import type { MsgKey } from "../i18n";
import {
  AMY_PRIMARY_TABS,
  isLegacyAmyWorkbenchTab,
  parseAmyTab,
  type AmyTab,
} from "../utils/amy";

const TAB_LABEL_KEY: Record<AmyTab, MsgKey> = {
  workflow: "amy.tabWorkflow",
  projects: "amy.tabProjects",
  memory: "amy.tabMemory",
  timeline: "amy.tabTimeline",
  lineage: "amy.tabLineage",
  system: "amy.tabSystem",
};

export default function AmyPage() {
  const { t } = useI18n();
  const { toast } = useToast();
  const queryClient = useQueryClient();
  const { data: user } = useCurrentUser();
  const { activeWorkspaceId } = useWorkspace();
  const [params, setParams] = useSearchParams();
  const navigate = useNavigate();
  const [settingsWorkspace, setSettingsWorkspace] = useState<BuildWorkspace | null>(null);
  const draftParam = params.get("draft") || "";
  // draft 是一次性交接：生成新会话输入后从 URL 去掉，刷新/返回不再重复注入。
  const [draftHandoff, setDraftHandoff] = useState<{ id: number; text: string } | null>(() =>
    draftParam ? { id: 1, text: draftParam } : null,
  );
  const consumedDraftRef = useRef<string | null>(draftParam || null);
  useEffect(() => {
    if (!draftParam) {
      consumedDraftRef.current = null;
      return;
    }
    if (consumedDraftRef.current !== draftParam) {
      consumedDraftRef.current = draftParam;
      setDraftHandoff((prev) => ({ id: (prev?.id ?? 0) + 1, text: draftParam }));
    }
    const next = new URLSearchParams(params);
    next.delete("draft");
    setParams(next, { replace: true });
  }, [draftParam, params, setParams]);
  const tab = parseAmyTab(params.get("tab"));
  const setTab = (next: AmyTab) => {
    const nextParams = new URLSearchParams(params);
    if (next === "workflow") nextParams.delete("tab");
    else nextParams.set("tab", next);
    nextParams.delete("section");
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

  const legacyWorkbench = isLegacyAmyWorkbenchTab(params.get("tab"));
  if (legacyWorkbench) return <Navigate to="/dashboard/workbench" replace />;

  const personal = user?.tenant_mode === "personal";
  if (!personal) {
    return (
      <div className={pageFrame("standard")}>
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
    <div className={pageFrame("wide", { fill: true })}>
      <h1 className="sr-only">{t("amy.title")}</h1>
      <div className="flex shrink-0 flex-wrap items-center gap-2">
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
        <WorkspaceSwitcher
          compact
          onManage={(workspace) => setSettingsWorkspace(workspace)}
          onOpenProjectState={(workspace) => {
            const next = new URLSearchParams(params);
            next.set("panel", "project");
            next.set("workspace", workspace.id);
            setParams(next, { replace: true });
          }}
        />
      </div>
      {/* 工作流保持挂载（隐藏时暂停轮询），切去记忆/时间线再回来不丢未确认草稿 */}
      <div
        className={`flex min-h-0 flex-1 flex-col overflow-hidden pt-4 ${
          tab === "workflow" ? "" : "hidden"
        }`}
      >
        <AmyWorkspace
          key={draftHandoff ? `draft-${draftHandoff.id}` : "workspace"}
          active={tab === "workflow"}
          initialDraft={draftHandoff?.text}
        />
      </div>
      {tab === "projects" ? (
        <div className="min-h-0 flex-1 overflow-y-auto pt-4">
          <ProjectWorkbench />
        </div>
      ) : tab !== "workflow" ? (
        <div className="min-h-0 flex-1 overflow-y-auto pt-4">
          <AmyRecords tab={tab} />
        </div>
      ) : null}
      {params.get("panel") === "project" && activeWorkspaceId && (
        <ProjectStatePanel
          workspaceId={activeWorkspaceId}
          onClose={() => {
            const next = new URLSearchParams(params);
            next.delete("panel");
            setParams(next, { replace: true });
          }}
          onNewTask={(text) => {
            navigate(
              `/amy?workspace=${encodeURIComponent(activeWorkspaceId)}&thread=new&draft=${encodeURIComponent(text)}`,
            );
          }}
        />
      )}
      <WorkspaceSettingsDialog
        key={settingsWorkspace?.id ?? "none"}
        workspace={settingsWorkspace}
        onClose={() => setSettingsWorkspace(null)}
      />
    </div>
  );
}
