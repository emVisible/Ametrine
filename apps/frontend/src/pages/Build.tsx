import { useEffect, useMemo, useRef, useState, type ComponentType, type ReactNode } from "react";
import { Link, useLocation, useNavigate, useParams } from "react-router";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  buildAPI,
  type BuildArtifact,
  type BuildContextRef,
  type BuildEvent,
  type BuildEventsResponse,
  type BuildInteraction,
  type BuildSession,
  type BuildWorkspace,
} from "../api/build";
import {
  Composer,
  EmptyState,
  ErrorNotice,
  MessageList,
  type ChatMessage,
} from "../components/chat";
import { ErrorState, Loading, Modal, StatusBadge } from "../components/ui";
import PluginStudio from "../components/build/PluginStudio";
import { ArtifactFinderButton } from "../components/build/ArtifactFinderButton";
import { WorkspaceFilesModal } from "../components/build/WorkspaceFilesModal";
import { ProjectStatePanel } from "../components/pa/ProjectStatePanel";
import { TaskCreateDialog } from "../components/pa/TaskCreateDialog";
import { paAPI, type PaTaskSpec } from "../api/pa";
import { BuildPermissionEditor } from "../components/build/BuildPermissionEditor";
import { BuildPermissionsModal, type PermissionScope } from "../components/build/BuildPermissionsModal";
import { AclButton } from "../components/AclDialog";
import { ArtifactTrash, ArtifactVersions } from "../components/build/ArtifactVersions";
import { LocalRefsPicker } from "../components/build/LocalRefsPicker";
import { ApprovalDetails } from "../components/build/ApprovalDetails";
import {
  ProcessGroup,
  ReasoningBlock,
  ToolCallBody,
  ToolResultBody,
} from "../components/build/ProcessGroup";
import type { MarkdownFileLinks } from "../components/Markdown";
import {
  approvalDetailsPayload,
  hasApprovalDetails,
} from "../components/build/approvalFormat";
import { AttachmentChips } from "../components/attachments";
import { attachmentPayload, useChatAttachments } from "../hooks/useChatAttachments";
import {
  AtSignIcon,
  BellIcon,
  ChevronDownIcon,
  ClockIcon,
  FileIcon,
  FolderIcon,
  GaugeIcon,
  GitBranchIcon,
  LayersIcon,
  MoreHorizontalIcon,
  PackageIcon,
  PlusIcon,
  RefreshIcon,
  SettingsIcon,
  ShieldIcon,
  SparkIcon,
  TerminalIcon,
  TrashIcon,
  WarningIcon,
} from "../components/icons";
import { useCurrentUser } from "../hooks/useAuth";
import { useConfirm } from "../hooks/useConfirm";
import { useI18n } from "../i18n/context";
import type { MsgKey } from "../i18n";
import {
  buildCapabilityPayload,
  capabilityFormFrom,
  chooseActiveWorkspace,
  effectiveCapabilities,
  filterWorkspaces,
  formatProjectRoots,
  presetFromForm,
  type CapabilityForm,
} from "../utils/buildProjects";
import {
  buildEffortOptions,
  buildModelMetaLabel,
  selectedBuildModel,
} from "../utils/buildModels";
import { mergeEvents, newestSeq, oldestSeq } from "../utils/buildEvents";
import { eventText, isProcessEvent } from "../utils/buildTranscript";
import {
  isBackgroundJobRunning,
  summarizeBackgroundJobs,
} from "../utils/buildBackgroundJobs";
import {
  browserNotificationPermission,
  diffBuildNotification,
  showBrowserNotification,
} from "../utils/buildNotifications";
import {
  candidateRefs,
  contextRefKey,
  contextRefLabel,
  contextRefSecondary,
  formatContextTokens,
  latestContextUsage,
  mergeContextRef,
  pruneRootContextRefs,
  slashCommandOf,
} from "../utils/buildContext";
import {
  formatBytes,
  gitStatusTone,
  resolveWorkspaceFileLink,
} from "../utils/buildFiles";

const PERMISSION_PRESET_LABEL_KEY: Record<ReturnType<typeof presetFromForm>, MsgKey> = {
  "read-only": "build.permReadOnly",
  "workspace-write": "build.permWorkspaceWrite",
  "danger-full-access": "build.permFullAccess",
};

const EFFORT_LABEL_KEY: Record<string, MsgKey> = {
  minimal: "build.effortMinimal",
  low: "build.effortLow",
  medium: "build.effortMedium",
  high: "build.effortHigh",
};

const WORKSPACE_ACCESS_KEY: Record<string, MsgKey> = {
  read: "admin.acl.relation.read",
  write: "admin.acl.relation.write",
  manage: "admin.acl.relation.manage",
  owner: "admin.acl.relation.owner",
};

function statusLabelKey(
  status: string,
): "build.idle" | "build.running" | "build.waiting" | "build.failed" | "build.interrupted" {
  if (status === "idle") return "build.idle";
  if (status === "running") return "build.running";
  if (status === "waiting") return "build.waiting";
  if (status === "interrupted") return "build.interrupted";
  return "build.failed";
}

function statusTone(status: string): "neutral" | "accent" | "warning" | "danger" | "success" {
  switch (status) {
    case "running":
      return "accent";
    case "waiting":
      return "warning";
    case "interrupted":
      return "warning";
    case "failed":
      return "danger";
    case "idle":
      return "success";
    default:
      return "neutral";
  }
}

function contextRefsOf(event: BuildEvent): BuildContextRef[] {
  const raw = event.data?.context_refs;
  return Array.isArray(raw)
    ? (raw.filter((item) => item && typeof item === "object") as BuildContextRef[])
    : [];
}

function ContextRefChips({
  refs,
  onRemove,
}: {
  refs: BuildContextRef[];
  onRemove?: (index: number) => void;
}) {
  const { t } = useI18n();
  if (refs.length === 0) return null;
  return (
    <div className="mt-1.5 flex flex-wrap gap-1.5">
      {refs.map((ref, index) => (
        <span
          key={`${ref.type}-${index}`}
          className="inline-flex items-center gap-1 rounded-[--radius-sm] border border-line-subtle bg-surface-sunken px-1.5 py-0.5 text-[10px] text-ink-muted"
        >
          @{contextRefLabel(ref)}
          {ref.truncated && (
            <span className="text-warning" title={t("build.refTruncatedHint")}>
              · {t("build.refTruncated")}
            </span>
          )}
          {onRemove && (
            <button
              type="button"
              aria-label="移除引用"
              className="text-ink-subtle hover:text-danger"
              onClick={() => onRemove(index)}
            >
              ×
            </button>
          )}
        </span>
      ))}
    </div>
  );
}

type ToolbarIcon = ComponentType<{ className?: string }>;

function ToolbarButton({
  icon: Icon,
  label,
  count,
  active = false,
  title,
  disabled = false,
  onClick,
}: {
  icon: ToolbarIcon;
  label: string;
  count?: string | number;
  active?: boolean;
  title?: string;
  disabled?: boolean;
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      title={title ?? label}
      aria-label={title ?? label}
      disabled={disabled}
      onClick={onClick}
      className={`inline-flex h-7 shrink-0 items-center gap-1.5 rounded-full px-2 text-[11px] font-medium transition-colors disabled:opacity-40 ${
        active
          ? "bg-accent-soft text-accent-ink hover:bg-accent-soft-hover"
          : "text-ink-muted hover:bg-surface-sunken hover:text-ink"
      }`}
    >
      <Icon className="h-3.5 w-3.5 shrink-0" />
      <span>{label}</span>
      {count !== undefined && count !== null && (
        <span className="rounded-full bg-surface-sunken px-1.5 font-mono text-[10px] leading-4 text-ink-subtle">
          {count}
        </span>
      )}
    </button>
  );
}

function MenuRow({
  icon: Icon,
  label,
  detail,
  to,
  danger = false,
  onClick,
}: {
  icon: ToolbarIcon;
  label: string;
  detail?: string;
  to?: string;
  danger?: boolean;
  onClick?: () => void;
}) {
  const className = `flex w-full items-center gap-2 rounded-[--radius-md] px-2 py-1.5 text-left text-[11px] transition-colors ${
    danger
      ? "text-danger hover:bg-danger-soft"
      : "text-ink-muted hover:bg-surface-hover hover:text-ink"
  }`;
  const content = (
    <>
      <Icon className="h-3.5 w-3.5 shrink-0" />
      <span className="min-w-0 flex-1 truncate">{label}</span>
      {detail && (
        <span className="max-w-[7rem] truncate text-[10px] text-ink-subtle">
          {detail}
        </span>
      )}
    </>
  );
  if (to) {
    return (
      <Link to={to} className={className} onClick={onClick} role="menuitem">
        {content}
      </Link>
    );
  }
  return (
    <button type="button" className={className} onClick={onClick} role="menuitem">
      {content}
    </button>
  );
}

function PillSelect({
  icon: Icon,
  iconClassName = "text-accent",
  label,
  title,
  value,
  disabled,
  onChange,
  children,
}: {
  icon: ToolbarIcon;
  iconClassName?: string;
  label: string;
  title?: string;
  value: string;
  disabled?: boolean;
  onChange: (value: string) => void;
  children: ReactNode;
}) {
  return (
    <label
      title={title}
      className={`inline-flex h-7 items-center gap-1.5 rounded-full border border-line-subtle bg-surface px-2.5 text-[11px] text-ink-muted transition-colors hover:border-line-strong ${
        disabled ? "opacity-50" : ""
      }`}
    >
      <Icon className={`h-3.5 w-3.5 shrink-0 ${iconClassName}`} />
      <select
        aria-label={label}
        value={value}
        disabled={disabled}
        onChange={(event) => onChange(event.target.value)}
        className="max-w-[11rem] cursor-pointer appearance-none bg-transparent text-[11px] font-medium text-ink outline-none disabled:cursor-not-allowed"
      >
        {children}
      </select>
      <ChevronDownIcon className="h-3 w-3 shrink-0 text-ink-subtle" />
    </label>
  );
}

function ContextMeter({
  used,
  window: contextWindow,
  percent,
  title,
}: {
  used: number;
  window: number;
  percent: number;
  title: string;
}) {
  const bounded = Math.max(0, Math.min(100, percent));
  const tone = bounded >= 80 ? "bg-warning" : "bg-accent";
  const percentLabel =
    contextWindow > 0
      ? percent === 0 && used > 0
        ? "<1%"
        : `${percent}%`
      : "—";
  return (
    <span
      title={title}
      className={`inline-flex h-7 items-center gap-2 rounded-full border bg-surface px-2.5 text-[10px] font-mono text-ink-subtle ${
        bounded >= 80 ? "border-warning/60" : "border-line-subtle"
      }`}
    >
      <span className="relative h-1.5 w-12 overflow-hidden rounded-full bg-surface-sunken">
        {(bounded > 0 || used > 0) && contextWindow > 0 && (
          <span
            className={`absolute inset-y-0 left-0 rounded-full ${tone}`}
            style={{ width: `${Math.min(100, Math.max(3, bounded))}%` }}
          />
        )}
      </span>
      <span className="font-semibold text-ink">{percentLabel}</span>
      <span className="hidden sm:inline">
        {formatContextTokens(used)}
        {contextWindow > 0 ? ` / ${formatContextTokens(contextWindow)}` : ""}
      </span>
    </span>
  );
}

function errorOf(event: BuildEvent): string | null {
  if (event.type === "ametrine/error" || event.type === "ametrine/interrupted") {
    return typeof event.data.message === "string" ? event.data.message : "build failed";
  }
  if (event.type === "turn/end") {
    const reason = event.data.reason as Record<string, unknown> | undefined;
    if (reason && reason.kind === "error") {
      const error = reason.error as Record<string, unknown> | undefined;
      if (error && typeof error.message === "string") return error.message;
      return "turn failed";
    }
  }
  return null;
}

function ErrorBody({ message }: { message: string }) {
  return (
    <div className="rounded-[--radius-md] border border-danger-border bg-danger-soft px-3 py-2 text-[--text-sm] text-danger">
      {message}
    </div>
  );
}

function InteractionCard({
  interaction,
  onRespond,
  busy,
}: {
  interaction: BuildInteraction;
  onRespond: (response: Record<string, unknown>) => void;
  busy: boolean;
}) {
  const { t } = useI18n();
  const [custom, setCustom] = useState<Record<string, string>>({});
  const [answers, setAnswers] = useState<Record<string, { selected: string[]; custom?: string }>>({});
  if (interaction.kind === "approval") {
    const details = approvalDetailsPayload(interaction.payload);
    const hasDetails = hasApprovalDetails(interaction.payload);
    const reason =
      typeof interaction.payload?.reason === "string" ? interaction.payload.reason.trim() : "";
    const requestedMode =
      details && typeof details.requested_mode === "string" ? details.requested_mode : "";
    return (
      <div className="rounded-[--radius-lg] border border-amber-300/60 bg-amber-50/70 px-3.5 py-2.5 dark:border-amber-500/30 dark:bg-amber-950/20">
        <div className="flex flex-wrap items-center gap-2">
          <WarningIcon className="h-4 w-4 text-amber-600 dark:text-amber-400" />
          <span className="text-[--text-sm] font-medium text-ink">{t("build.approvalTitle")}</span>
          <span className="font-mono text-[11px] text-ink-subtle">
            {String(interaction.payload?.toolName ?? "")}
          </span>
          {requestedMode ? (
            <span className="rounded-[--radius-sm] border border-amber-300/60 px-1.5 py-0.5 font-mono text-[10px] text-amber-700 dark:border-amber-500/30 dark:text-amber-300">
              {t("build.approvalMode", { mode: requestedMode })}
            </span>
          ) : null}
        </div>
        {hasDetails && details ? (
          <ApprovalDetails details={details} t={t} />
        ) : (
          <p className="mt-2 rounded-[--radius-md] border border-danger-border bg-danger-soft px-2.5 py-1.5 text-[11px] text-danger">
            {t("build.approvalMissing")}
          </p>
        )}
        {reason ? (
          <div className="mt-2 rounded-[--radius-md] border border-line-subtle px-2.5 py-1.5 text-[11px] text-ink-muted">
            <div className="text-[10px] text-ink-subtle">{t("build.modelReason")}</div>
            <p className="mt-0.5 whitespace-pre-wrap">{reason}</p>
          </div>
        ) : null}
        <p className="mt-1 text-[11px] text-ink-subtle">{t("build.approvalDesc")}</p>
        <div className="mt-2 flex flex-wrap gap-2">
          <button
            type="button"
            className="a-btn a-btn-ghost !py-1 text-[11px]"
            disabled={busy}
            onClick={() => onRespond({ outcome: "rejected" })}
          >
            {t("build.reject")}
          </button>
          <button
            type="button"
            className="a-btn a-btn-danger !py-1 text-[11px]"
            disabled={busy || !hasDetails}
            onClick={() => onRespond({ outcome: "allowed-once" })}
          >
            {t("build.allowOnce")}
          </button>
        </div>
      </div>
    );
  }
  const questions = Array.isArray(interaction.payload?.questions)
    ? (interaction.payload.questions as Record<string, unknown>[])
    : [];
  const answer = (question: Record<string, unknown>, selected: string[], customText?: string) => {
    const id = String(question.id ?? "");
    if (questions.length === 1) {
      onRespond({
        answers: [{ id, selected, ...(customText ? { custom: customText } : {}) }],
      });
      return;
    }
    setAnswers((prev) => ({ ...prev, [id]: { selected, ...(customText ? { custom: customText } : {}) } }));
  };
  const submitAll = () =>
    onRespond({
      answers: questions.map((question) => {
        const id = String(question.id ?? "");
        const value = answers[id] ?? { selected: [] };
        return { id, ...value };
      }),
    });
  return (
    <div className="rounded-[--radius-lg] border border-line bg-surface-sunken px-3.5 py-2.5">
      <div className="text-[--text-sm] font-medium text-ink">{t("build.questionTitle")}</div>
      <div className="mt-2 space-y-2">
        {questions.map((question, index) => {
          const id = String(question.id ?? index);
          const options = Array.isArray(question.options)
            ? (question.options as Record<string, unknown>[])
            : [];
          return (
            <div key={id}>
              {typeof question.header === "string" && (
                <div className="text-[11px] font-medium text-ink-subtle">{question.header}</div>
              )}
              <p className="whitespace-pre-wrap text-[--text-sm] text-ink">
                {String(question.question ?? "")}
              </p>
              {options.length > 0 ? (
                <div className="mt-1.5 flex flex-wrap gap-1.5">
                  {options.map((option) => {
                    const label = String(option.label ?? "");
                    return (
                      <button
                        key={label}
                        type="button"
                        className="a-btn a-btn-ghost !py-1 text-[11px]"
                        disabled={busy}
                        onClick={() => answer(question, [label])}
                      >
                        {label}
                      </button>
                    );
                  })}
                </div>
              ) : (
                <div className="mt-1.5 flex gap-2">
                  <input
                    className="a-input min-w-0 flex-1"
                    placeholder={t("build.questionFallback")}
                    value={custom[id] ?? ""}
                    onChange={(event) => setCustom((prev) => ({ ...prev, [id]: event.target.value }))}
                  />
                  <button
                    type="button"
                    className="a-btn a-btn-primary !py-1 text-[11px]"
                    disabled={busy || !(custom[id] ?? "").trim()}
                    onClick={() => answer(question, [], (custom[id] ?? "").trim())}
                  >
                    {t("build.answer")}
                  </button>
                </div>
              )}
            </div>
          );
        })}
      </div>
      {questions.length > 1 && (
        <div className="mt-2 flex justify-end">
          <button
            type="button"
            className="a-btn a-btn-primary !py-1 text-[11px]"
            disabled={busy || questions.some((question) => !answers[String(question.id ?? "")])}
            onClick={submitAll}
          >
            {t("build.answer")}
          </button>
        </div>
      )}
    </div>
  );
}

export default function BuildPage() {
  const { t } = useI18n();
  const { sessionId } = useParams();
  const location = useLocation();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { data: user } = useCurrentUser();
  const isAdmin = user?.permissions?.includes("admin") ?? false;
  const [input, setInput] = useState("");
  const [respondingId, setRespondingId] = useState<string | null>(null);
  const [artifactsOpen, setArtifactsOpen] = useState(false);
  const [projectOpen, setProjectOpen] = useState(false);
  const [paPanelOpen, setPaPanelOpen] = useState(false);
  const [taskCreate, setTaskCreate] = useState<{ goal: string; title?: string } | null>(null);
  const [headerMenuOpen, setHeaderMenuOpen] = useState(false);
  const [toolsMenuOpen, setToolsMenuOpen] = useState(false);
  const headerMenuRef = useRef<HTMLDivElement>(null);
  const toolsMenuRef = useRef<HTMLDivElement>(null);
  const [projectFilter, setProjectFilter] = useState("");
  const [selectedProjectId, setSelectedProjectId] = useState<string | null>(() => {
    try {
      return window.localStorage.getItem("ametrine.build.selectedProjectId");
    } catch {
      return null;
    }
  });
  const [editProjectName, setEditProjectName] = useState("");
  const [newProjectName, setNewProjectName] = useState("");
  const [newProjectPath, setNewProjectPath] = useState("");
  const [settingsProject, setSettingsProject] = useState<BuildWorkspace | null>(null);
  const [deleteProjectFiles, setDeleteProjectFiles] = useState(false);
  const [capForm, setCapForm] = useState<CapabilityForm>(() => capabilityFormFrom(undefined));
  const [permissionsModal, setPermissionsModal] = useState<{
    workspace: BuildWorkspace;
    session: BuildSession | null;
    scope: PermissionScope;
  } | null>(null);
  const [olderState, setOlderState] = useState<{
    sessionId: string;
    events: BuildEvent[];
    hasMore: boolean;
  } | null>(null);
  const [loadingOlder, setLoadingOlder] = useState(false);
  const [jobsOpen, setJobsOpen] = useState(false);
  const [filesOpen, setFilesOpen] = useState(false);
  const [gitOpen, setGitOpen] = useState(false);
  const [selectedFilePath, setSelectedFilePath] = useState<string | null>(null);
  const [diffPath, setDiffPath] = useState<string | null>(null);
  const [commitMessage, setCommitMessage] = useState("");
  const [refsModalOpen, setRefsModalOpen] = useState(false);
  const [refQuery, setRefQuery] = useState("");
  const [contextRefs, setContextRefs] = useState<BuildContextRef[]>([]);
  const [slashOpen, setSlashOpen] = useState(false);
  const [importArtifact, setImportArtifact] = useState<BuildArtifact | null>(null);
  const [importDb, setImportDb] = useState("");
  const [importCollection, setImportCollection] = useState("");
  const [importConfirm, setImportConfirm] = useState(false);
  const [versionsArtifactId, setVersionsArtifactId] = useState<string | null>(null);
  const [sendMode, setSendMode] = useState<"queue" | "steer">("queue");
  const [viewMode, setViewMode] = useState<"dialogue" | "process">("dialogue");
  const [notifyPermission, setNotifyPermission] = useState<
    NotificationPermission | "unsupported"
  >(() => browserNotificationPermission());
  const lastSeqRef = useRef(0);
  const hasRunningJobsRef = useRef(false);
  useEffect(() => {
    if (!headerMenuOpen && !toolsMenuOpen) return;
    const onDoc = (event: MouseEvent) => {
      if (
        headerMenuOpen &&
        headerMenuRef.current &&
        !headerMenuRef.current.contains(event.target as Node)
      ) {
        setHeaderMenuOpen(false);
      }
      if (
        toolsMenuOpen &&
        toolsMenuRef.current &&
        !toolsMenuRef.current.contains(event.target as Node)
      ) {
        setToolsMenuOpen(false);
      }
    };
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setHeaderMenuOpen(false);
        setToolsMenuOpen(false);
      }
    };
    document.addEventListener("mousedown", onDoc);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDoc);
      document.removeEventListener("keydown", onKey);
    };
  }, [headerMenuOpen, toolsMenuOpen]);
  const {
    attachments,
    uploading,
    addFiles,
    removeAttachment,
    clearAttachments,
  } = useChatAttachments();
  const isPlugins = location.pathname === "/build/plugins";

  const status = useQuery({
    queryKey: ["build", "status"],
    queryFn: buildAPI.status,
    refetchInterval: 30_000,
  });
  const sessions = useQuery({
    queryKey: ["build", "sessions", { limit: 50 }],
    queryFn: () => buildAPI.sessions({ limit: 50 }),
    refetchInterval: 15_000,
  });
  const workspaces = useQuery({
    queryKey: ["build", "workspaces"],
    queryFn: buildAPI.allWorkspaces,
    refetchInterval: 30_000,
  });
  const buildModels = useQuery({
    queryKey: ["build", "models"],
    queryFn: buildAPI.models,
    staleTime: 30_000,
  });
  const projectRoots = useQuery({
    queryKey: ["build", "project-roots"],
    queryFn: buildAPI.projectRoots,
    staleTime: 60_000,
  });
  const detail = useQuery({
    queryKey: ["build", "session", sessionId],
    queryFn: () => buildAPI.session(sessionId!),
    enabled: !!sessionId && !isPlugins,
    refetchInterval: (query) => {
      const value = query.state.data;
      if (!value) return false;
      const active =
        value.session.status === "running" || value.session.status === "waiting";
      return active || hasRunningJobsRef.current ? 1500 : false;
    },
  });
  const activeWorkspaceId = detail.data?.session.workspace_id ?? null;
  const paProject = useQuery({
    queryKey: ["pa", "project", activeWorkspaceId],
    queryFn: () => paAPI.getProject(activeWorkspaceId!),
    enabled: !!activeWorkspaceId && !isPlugins,
    refetchInterval: 20_000,
  });
  const paBriefPreview = useQuery({
    queryKey: ["pa", "project", "brief", activeWorkspaceId],
    queryFn: () => paAPI.briefPreview(activeWorkspaceId!),
    enabled: !!activeWorkspaceId && !isPlugins && (projectOpen || paPanelOpen),
    staleTime: 15_000,
  });
  const createPaTask = useMutation({
    mutationFn: (spec: PaTaskSpec) => paAPI.createTask(spec),
    onSuccess: (task) => {
      setTaskCreate(null);
      queryClient.invalidateQueries({ queryKey: ["pa", "project", activeWorkspaceId] });
      queryClient.invalidateQueries({ queryKey: ["pa", "projects"] });
      queryClient.invalidateQueries({ queryKey: ["pa", "tasks"] });
      const sid = task.session_id || task.build_session_id;
      if (sid) navigate(`/build/${sid}`);
    },
  });
  const refCandidates = useQuery({
    queryKey: ["build", "ref-candidates", activeWorkspaceId, refQuery],
    queryFn: () => buildAPI.refCandidates(activeWorkspaceId ?? undefined, refQuery),
    enabled: refsModalOpen || importArtifact !== null,
  });
  const gitStatus = useQuery({
    queryKey: ["build", "git-status", activeWorkspaceId],
    queryFn: () => buildAPI.workspaceGitStatus(activeWorkspaceId!),
    enabled: gitOpen && !!activeWorkspaceId,
  });
  const gitDiff = useQuery({
    queryKey: ["build", "git-diff", activeWorkspaceId, diffPath],
    queryFn: () =>
      buildAPI.workspaceGitDiff(activeWorkspaceId!, diffPath || undefined),
    enabled: gitOpen && !!activeWorkspaceId && diffPath !== null,
  });

  const busyNow =
    detail.data?.session.status === "running" || detail.data?.session.status === "waiting";
  const live = useQuery({
    queryKey: ["build", "live", sessionId],
    queryFn: () => buildAPI.live(sessionId!),
    enabled: !!sessionId && !isPlugins,
    refetchInterval: busyNow ? 250 : false,
  });

  const detailEvents = useMemo(() => detail.data?.events ?? [], [detail.data]);
  const olderEvents = useMemo(
    () => (olderState && olderState.sessionId === sessionId ? olderState.events : []),
    [olderState, sessionId],
  );
  const baseEvents = useMemo(
    () => mergeEvents(olderEvents, detailEvents),
    [olderEvents, detailEvents],
  );
  const baseHasRunningJobs = useMemo(
    () =>
      summarizeBackgroundJobs(baseEvents).some(isBackgroundJobRunning),
    [baseEvents],
  );
  // 运行时按 after_seq 增量追平，结果累加在 tail query 的缓存里，不覆盖已加载的旧事件。
  const tail = useQuery({
    queryKey: ["build", "tail", sessionId],
    queryFn: async (): Promise<BuildEventsResponse> => {
      const previous = queryClient.getQueryData<BuildEventsResponse>([
        "build",
        "tail",
        sessionId,
      ]);
      const after = lastSeqRef.current;
      const response = await buildAPI.events(
        sessionId!,
        after > 0 ? { after_seq: after, limit: 200 } : { limit: 100 },
      );
      return {
        ...response,
        events: mergeEvents(previous?.events ?? [], response.events),
      };
    },
    enabled:
      !!sessionId &&
      !isPlugins &&
      (busyNow || baseHasRunningJobs),
    refetchInterval: 1500,
  });
  const events = useMemo(
    () => mergeEvents(baseEvents, tail.data?.events ?? []),
    [baseEvents, tail.data],
  );
  const backgroundJobs = useMemo(() => summarizeBackgroundJobs(events), [events]);
  const runningBackgroundJobs = backgroundJobs.filter(isBackgroundJobRunning).length;
  const hasRunningBackgroundJobs = useMemo(
    () => backgroundJobs.some(isBackgroundJobRunning),
    [backgroundJobs],
  );
  const hasOlder =
    olderState && olderState.sessionId === sessionId
      ? olderState.hasMore
      : Boolean(
          detail.data?.has_more &&
            String(detail.data.session.id) === sessionId,
        );
  useEffect(() => {
    lastSeqRef.current = newestSeq(events) ?? 0;
    hasRunningJobsRef.current = hasRunningBackgroundJobs;
  }, [events, hasRunningBackgroundJobs]);

  const lastLiveText = useRef("");
  useEffect(() => {
    const text = live.data?.text ?? "";
    // live 是内存增量，最终内容在 build_event。后端清空 live 时立刻补拉详情，
    // 并用 after_seq 追平最后事件，避免「增量消失 → 最终回复不出现」的空窗。
    if (lastLiveText.current && !text) {
      void detail.refetch();
      const id = sessionId;
      const last = lastSeqRef.current;
      if (id && last > 0) {
        void buildAPI
          .events(id, { after_seq: last, limit: 500 })
          .then((response) => {
            if (response.events.length > 0) {
              queryClient.setQueryData<BuildEventsResponse>(
                ["build", "tail", id],
                (previous) => ({
                  ...(previous ?? response),
                  events: mergeEvents(previous?.events ?? [], response.events),
                }),
              );
            }
          })
          .catch(() => {
            /* 详情轮询会兜底 */
          });
      }
    }
    lastLiveText.current = text;
  }, [detail, live.data, queryClient, sessionId]);

  const loadOlder = async () => {
    if (!sessionId || loadingOlder || !hasOlder) return;
    const oldest = oldestSeq(events);
    if (oldest == null) return;
    const id = sessionId;
    setLoadingOlder(true);
    try {
      const response = await buildAPI.events(id, {
        before_seq: oldest,
        limit: 80,
      });
      setOlderState((previous) => ({
        sessionId: id,
        events: mergeEvents(
          previous && previous.sessionId === id ? previous.events : [],
          response.events,
        ),
        hasMore: Boolean(response.has_more),
      }));
    } catch {
      /* 保留按钮，可重试 */
    } finally {
      setLoadingOlder(false);
    }
  };

  const activeProjects = useMemo(
    () => (workspaces.data ?? []).filter((item) => !item.archived),
    [workspaces.data],
  );
  const archivedProjects = useMemo(
    () => (workspaces.data ?? []).filter((item) => Boolean(item.archived)),
    [workspaces.data],
  );
  const activeWorkspace = chooseActiveWorkspace(
    activeProjects,
    detail.data?.session.workspace_id,
    selectedProjectId,
  );
  const create = useMutation({
    mutationFn: (args: { kind: "build" | "creator"; workspace_id?: string }) =>
      buildAPI.createSession(args.kind, "", args.workspace_id),
    onSuccess: (session) => {
      queryClient.invalidateQueries({ queryKey: ["build", "sessions"] });
      setProjectOpen(false);
      navigate(`/build/${session.id}`);
    },
  });
  const rememberProject = (id: string) => {
    setSelectedProjectId(id);
    try {
      window.localStorage.setItem("ametrine.build.selectedProjectId", id);
    } catch {
      /* 隐私模式等无法写 localStorage 时仍保留本次选择 */
    }
  };
  const createProject = useMutation({
    mutationFn: (body: { name: string; path: string }) =>
      buildAPI.createWorkspace({
        name: body.name.trim(),
        ...(body.path.trim() ? { path: body.path.trim() } : {}),
      }),
    onSuccess: (workspace) => {
      queryClient.invalidateQueries({ queryKey: ["build", "workspaces"] });
      rememberProject(workspace.id);
      setNewProjectName("");
      setNewProjectPath("");
      setProjectFilter("");
      setProjectOpen(false);
      navigate("/build");
    },
  });
  const renameProject = useMutation({
    mutationFn: ({ id, name }: { id: string; name: string }) =>
      buildAPI.patchWorkspace(id, { name: name.trim() }),
    onSuccess: (workspace) => {
      queryClient.invalidateQueries({ queryKey: ["build", "workspaces"] });
      queryClient.invalidateQueries({ queryKey: ["build", "sessions"] });
      setSettingsProject(workspace);
      setEditProjectName(workspace.name);
    },
  });
  const saveProjectCaps = useMutation({
    mutationFn: ({
      id,
      capabilities,
    }: {
      id: string;
      capabilities: ReturnType<typeof buildCapabilityPayload>;
    }) =>
      buildAPI.patchWorkspace(id, { capabilities, confirm: true }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["build", "workspaces"] });
      queryClient.invalidateQueries({ queryKey: ["build", "sessions"] });
      queryClient.invalidateQueries({ queryKey: ["build", "session", sessionId] });
      queryClient.invalidateQueries({ queryKey: ["build", "status"] });
      setSettingsProject(null);
    },
  });
  const setProjectArchived = useMutation({
    mutationFn: ({ id, archived }: { id: string; archived: boolean }) =>
      buildAPI.patchWorkspace(id, { archived, confirm: true }),
    onSuccess: (workspace) => {
      queryClient.invalidateQueries({ queryKey: ["build", "workspaces"] });
      queryClient.invalidateQueries({ queryKey: ["build", "sessions"] });
      queryClient.invalidateQueries({ queryKey: ["build", "status"] });
      setSettingsProject(workspace);
      if (workspace.archived && detail.data?.session.workspace_id === workspace.id) {
        navigate("/build");
      }
    },
  });
  const deleteProject = useMutation({
    mutationFn: ({ id, deleteFiles }: { id: string; deleteFiles: boolean }) =>
      buildAPI.deleteWorkspace(id, deleteFiles),
    onSuccess: (_result, variables) => {
      queryClient.invalidateQueries({ queryKey: ["build", "workspaces"] });
      queryClient.invalidateQueries({ queryKey: ["build", "sessions"] });
      queryClient.invalidateQueries({ queryKey: ["build", "status"] });
      setSettingsProject(null);
      if (activeWorkspace?.id === variables.id) navigate("/build");
    },
  });
  const saveSessionModel = useMutation({
    mutationFn: ({
      id,
      model,
      reasoning_effort,
      variant,
    }: {
      id: string;
      model?: string;
      reasoning_effort?: string;
      variant?: string;
    }) => buildAPI.patchSessionModel(id, { model, reasoning_effort, variant }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["build", "session", sessionId] });
      queryClient.invalidateQueries({ queryKey: ["build", "sessions"] });
      queryClient.invalidateQueries({ queryKey: ["build", "status"] });
      queryClient.invalidateQueries({ queryKey: ["build", "models"] });
    },
  });
  const confirm = useConfirm();
  const remove = useMutation({
    mutationFn: () => buildAPI.deleteSession(sessionId!),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["build", "sessions"] });
      navigate("/build");
    },
  });

  const send = useMutation({
    mutationFn: ({
      text,
      mode,
      contextRefs: refs = [],
    }: {
      text: string;
      mode: "queue" | "steer";
      contextRefs?: BuildContextRef[];
    }) =>
      buildAPI.send(
        sessionId!,
        text,
        attachmentPayload(attachments),
        mode,
        refs,
      ),
    onSuccess: () => {
      setInput("");
      clearAttachments();
      setContextRefs([]);
      setSlashOpen(false);
      queryClient.invalidateQueries({ queryKey: ["build", "session", sessionId] });
      queryClient.invalidateQueries({ queryKey: ["build", "sessions"] });
    },
  });

  const runCommand = useMutation({
    mutationFn: (command: string) => buildAPI.command(sessionId!, command),
    onSuccess: () => {
      setInput("");
      setSlashOpen(false);
      queryClient.invalidateQueries({ queryKey: ["build", "session", sessionId] });
      queryClient.invalidateQueries({ queryKey: ["build", "sessions"] });
    },
  });

  const importArtifactMutation = useMutation({
    mutationFn: ({
      artifactId,
      databaseName,
      collectionName,
    }: {
      artifactId: string;
      databaseName: string;
      collectionName: string;
    }) =>
      buildAPI.importArtifact(sessionId!, artifactId, {
        database_name: databaseName,
        collection_name: collectionName,
        confirm: true,
      }),
    onSuccess: () => {
      setImportArtifact(null);
      setImportDb("");
      setImportCollection("");
      setImportConfirm(false);
      queryClient.invalidateQueries({ queryKey: ["build", "session", sessionId] });
      queryClient.invalidateQueries({ queryKey: ["build", "ref-candidates"] });
    },
  });

  const commitGit = useMutation({
    mutationFn: (message: string) =>
      buildAPI.workspaceGitCommit(activeWorkspaceId!, message, true),
    onSuccess: () => {
      setCommitMessage("");
      setDiffPath(null);
      queryClient.invalidateQueries({ queryKey: ["build", "git-status", activeWorkspaceId] });
      queryClient.invalidateQueries({ queryKey: ["build", "git-diff", activeWorkspaceId] });
      queryClient.invalidateQueries({ queryKey: ["build", "tree", activeWorkspaceId] });
      queryClient.invalidateQueries({ queryKey: ["build", "file", activeWorkspaceId] });
    },
  });

  const cancel = useMutation({
    mutationFn: () => buildAPI.cancel(sessionId!),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["build", "live", sessionId] });
      queryClient.invalidateQueries({ queryKey: ["build", "session", sessionId] });
      queryClient.invalidateQueries({ queryKey: ["build", "sessions"] });
    },
  });

  const continueTurn = useMutation({
    mutationFn: () => buildAPI.continueSession(sessionId!),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["build", "session", sessionId] });
      queryClient.invalidateQueries({ queryKey: ["build", "sessions"] });
    },
  });

  const killJob = useMutation({
    mutationFn: (jobId: string) => buildAPI.killJob(sessionId!, jobId),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["build", "session", sessionId] });
    },
  });

  const respond = useMutation({
    mutationFn: ({ interaction, response }: { interaction: BuildInteraction; response: Record<string, unknown> }) =>
      buildAPI.respond(sessionId!, interaction.id, response),
    onMutate: ({ interaction }) => setRespondingId(interaction.id),
    onSettled: () => {
      setRespondingId(null);
      queryClient.invalidateQueries({ queryKey: ["build", "session", sessionId] });
    },
  });

  const bootstrap = useMutation({
    mutationFn: buildAPI.bootstrap,
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["build", "status"] }),
  });

  useEffect(() => {
    const list = sessions.data?.items ?? [];
    if (!isPlugins && !sessionId && list.length) {
      const first = list[0];
      if (first) navigate(`/build/${first.id}`, { replace: true });
    }
  }, [isPlugins, navigate, sessionId, sessions.data]);

  const projectList: BuildWorkspace[] = activeProjects;
  const visibleProjects = filterWorkspaces(projectList, projectFilter);
  const visibleArchivedProjects = filterWorkspaces(archivedProjects, projectFilter);
  const activeSession = detail.data?.session;
  const paRevision = paProject.data?.state?.revision ?? 0;
  const paSync = paProject.data?.sync;
  const paPendingSync = (paSync?.pending_jobs ?? 0) + (paSync?.running_jobs ?? 0);
  const paSessionInfo = paProject.data?.sessions?.find(
    (item) => item.id === activeSession?.id,
  );
  const paCheckpoint = paSessionInfo?.latest_checkpoint ?? null;
  const activeCapabilities = activeWorkspace
    ? effectiveCapabilities(activeWorkspace.capabilities, activeSession?.capabilities_override)
    : undefined;
  const activePreset = activeCapabilities
    ? presetFromForm(capabilityFormFrom(activeCapabilities))
    : "workspace-write";
  const openPermissions = (scope: PermissionScope = activeSession ? "session" : "project") => {
    if (!activeWorkspace) return;
    setPermissionsModal({
      workspace: activeWorkspace,
      session: activeSession ?? null,
      scope,
    });
  };
  const createInWorkspace = (kind: "build" | "creator", workspaceId?: string) =>
    create.mutate({ kind, workspace_id: workspaceId ?? activeWorkspace?.id });
  const switchProject = (project: BuildWorkspace) => {
    rememberProject(project.id);
    setProjectFilter("");
    setProjectOpen(false);
    navigate("/build");
  };

  const openProjectSettings = (project: BuildWorkspace) => {
    setSettingsProject(project);
    setEditProjectName(project.name);
    setDeleteProjectFiles(false);
    renameProject.reset();
    setCapForm(capabilityFormFrom(project.capabilities));
    setProjectOpen(false);
  };
  const submitProjectArchive = async () => {
    if (!settingsProject) return;
    const nextArchived = !settingsProject.archived;
    const ok = await confirm({
      title: t(
        nextArchived ? "build.projectArchiveTitle" : "build.projectRestoreTitle",
        { name: settingsProject.name },
      ),
      message: t(
        nextArchived ? "build.projectArchiveHint" : "build.projectRestoreHint",
      ),
      confirmLabel: t(nextArchived ? "build.projectArchive" : "build.projectRestore"),
      tone: nextArchived ? "danger" : "accent",
    });
    if (ok) {
      setProjectArchived.mutate({ id: settingsProject.id, archived: nextArchived });
    }
  };
  const submitProjectDelete = async () => {
    if (!settingsProject) return;
    const ok = await confirm({
      title: t("build.projectDeleteTitle", { name: settingsProject.name }),
      message: t("build.projectDeleteMessage"),
      confirmLabel: t("build.projectDelete"),
      tone: "danger",
    });
    if (ok) {
      deleteProject.mutate({
        id: settingsProject.id,
        deleteFiles: deleteProjectFiles,
      });
    }
  };
  const submitProjectCaps = async () => {
    if (!settingsProject) return;
    const payload = buildCapabilityPayload(capForm);
    const ok = await confirm({
      title: t("build.capsConfirmTitle"),
      message: t("build.capsConfirmMessage", {
        summary: t(PERMISSION_PRESET_LABEL_KEY[presetFromForm(capForm)]),
      }),
      confirmLabel: t("build.capsSave"),
      tone: "accent",
    });
    if (ok) {
      saveProjectCaps.mutate({ id: settingsProject.id, capabilities: payload });
    }
  };

  const interactions = useMemo(() => detail.data?.interactions ?? [], [detail.data]);
  const pending = useMemo(
    () => interactions.filter((item) => item.status === "pending"),
    [interactions],
  );
  const artifacts = useMemo(() => detail.data?.artifacts ?? [], [detail.data]);
  const trash = useMemo(() => detail.data?.trash ?? [], [detail.data]);
  const refreshArtifacts = () => {
    void detail.refetch();
    if (filesOpen && activeWorkspaceId) {
      void queryClient.invalidateQueries({
        queryKey: ["build", "tree", activeWorkspaceId],
      });
      void queryClient.invalidateQueries({
        queryKey: ["build", "file", activeWorkspaceId],
      });
      void queryClient.invalidateQueries({
        queryKey: ["build", "file-raw", activeWorkspaceId],
      });
    }
  };
  const activeWorkspaceRoot = activeWorkspace?.root_path;
  const fileLinks = useMemo<MarkdownFileLinks | undefined>(() => {
    const root = activeWorkspaceRoot;
    if (!root) return undefined;
    return {
      resolve: (href) => resolveWorkspaceFileLink(root, href),
      open: (target) => {
        setSelectedFilePath(target.isDirectory ? null : target.path);
        setFilesOpen(true);
      },
    };
  }, [activeWorkspaceRoot]);
  const runs = useMemo(() => detail.data?.runs ?? [], [detail.data]);
  const ready = status.data?.ready !== false;
  const busy = activeSession?.status === "running" || activeSession?.status === "waiting";
  const modelOptions = buildModels.data?.models ?? [];
  const selectedModelValue = activeSession
    ? selectedBuildModel(activeSession.model, modelOptions)
    : "";
  const selectedModelOption = modelOptions.find((item) => item.id === selectedModelValue);
  const modelVariants = selectedModelOption?.variants ?? [];
  const hasModelVariants = modelVariants.length > 0;
  const effortOptions = buildEffortOptions(buildModels.data?.efforts);
  const modelSwitchDisabled = !activeSession || busy || saveSessionModel.isPending;
  const contextUsage = latestContextUsage(
    events,
    selectedModelValue || activeSession?.model || "",
    selectedModelOption?.metadata.context_window ?? 0,
  );
  const lastPrompt = useMemo(() => {
    const event = [...events].reverse().find((item) => item.type === "ametrine/prompt");
    return {
      event,
      text: event ? eventText(event) : "",
      refs: event ? contextRefsOf(event) : [],
    };
  }, [events]);
  const lastPromptEvent = lastPrompt.event;
  const lastPromptText = lastPrompt.text;
  const lastPromptRefs = lastPrompt.refs;
  const pendingKey = pending.map((item) => item.id).join(",");
  const latestRunError =
    runs[0] && runs[0].status === "failed" ? runs[0].error ?? null : null;
  const prevNotifyRef = useRef<{
    sessionId: string;
    status: string;
    pendingIds: string[];
    error?: string | null;
  } | null>(null);
  const lastNotifyKeyRef = useRef<string | null>(null);

  useEffect(() => {
    if (!activeSession) return;
    const next = {
      sessionId: activeSession.id,
      status: activeSession.status,
      pendingIds: pendingKey ? pendingKey.split(",") : [],
      error: latestRunError,
    };
    const previous = prevNotifyRef.current;
    prevNotifyRef.current = next;
    if (!previous) return;
    const note = diffBuildNotification(previous, next);
    if (!note || lastNotifyKeyRef.current === note.key) return;
    lastNotifyKeyRef.current = note.key;
    showBrowserNotification(note);
  }, [activeSession, pendingKey, latestRunError]);

  const requestBrowserNotify = async () => {
    if (notifyPermission !== "default") return;
    try {
      const result = await Notification.requestPermission();
      setNotifyPermission(result);
    } catch {
      /* 浏览器拒绝或环境不支持 */
    }
  };

  const transcript = useMemo<ChatMessage[]>(() => {
    const messages: ChatMessage[] = [];
    const dialogue = viewMode === "dialogue";
    let processEvents: BuildEvent[] = [];
    let groupAnchor = "start";

    const flushProcess = (opts?: { running?: boolean; liveReasoning?: string }) => {
      if (!processEvents.length && !opts?.running && !opts?.liveReasoning) return;
      messages.push({
        // 以前一条人类可见消息为锚：实时过程从「空组」变成第一批工具事件时不换 key、不丢展开状态
        id: `process-${groupAnchor}-${messages.length}`,
        role: "assistant",
        content: "",
        bare: true,
        body: (
          <ProcessGroup
            events={processEvents}
            running={!!opts?.running}
            liveReasoning={opts?.liveReasoning}
          />
        ),
      });
      processEvents = [];
    };

    const anchor = (event: BuildEvent) => {
      groupAnchor = String(event.seq ?? messages.length);
    };

    for (const event of events) {
      if (dialogue && isProcessEvent(event)) {
        processEvents.push(event);
        continue;
      }
      if (event.type === "ametrine/prompt") {
        if (dialogue) flushProcess();
        anchor(event);
        const meta = Array.isArray(event.data.attachments)
          ? (event.data.attachments as { name: string; size?: number | null; truncated?: boolean }[])
          : [];
        const refs = contextRefsOf(event);
        const isLastPrompt = lastPromptEvent?.seq === event.seq;
        const footer =
          meta.length ||
          refs.length ||
          (isLastPrompt && lastPromptText && !busy) ? (
            <div>
              <AttachmentChips items={meta} compact />
              <ContextRefChips refs={refs} />
              {isLastPrompt && lastPromptText && !busy && (
                <div className="mt-1.5 flex items-center gap-1.5">
                  <button
                    type="button"
                    className="a-btn a-btn-ghost !px-2 !py-0.5 text-[10px]"
                    disabled={send.isPending}
                    onClick={() =>
                      send.mutate({
                        text: lastPromptText,
                        mode: "queue",
                        contextRefs: lastPromptRefs,
                      })
                    }
                  >
                    {t("build.retrySend")}
                  </button>
                  <button
                    type="button"
                    className="a-btn a-btn-ghost !px-2 !py-0.5 text-[10px]"
                    onClick={() => {
                      setInput(lastPromptText);
                      setContextRefs(lastPromptRefs);
                      setSlashOpen(false);
                    }}
                  >
                    {t("build.editLast")}
                  </button>
                </div>
              )}
            </div>
          ) : undefined;
        messages.push({
          id: `prompt-${event.seq}`,
          role: "user",
          content: eventText(event),
          footer,
        });
      } else if (event.type === "ametrine/command") {
        if (dialogue) flushProcess();
        anchor(event);
        messages.push({
          id: `command-${event.seq}`,
          role: "user",
          content: eventText(event),
          label: t("build.commandLabel"),
        });
      } else if (event.type === "assistant/message") {
        // 空文本的 assistant/message 是每步开头的占位事件：不能让它把连续工具过程切断；
        // 只有真的产出正文时才作为人的视图节点并把前面的执行过程收成一组。
        const text = eventText(event);
        if (!text.trim()) continue;
        if (dialogue) flushProcess();
        anchor(event);
        const reasoning = typeof event.data.reasoning === "string" ? event.data.reasoning : "";
        messages.push({
          id: `assistant-${event.seq}`,
          role: "assistant",
          content: text,
          footer: reasoning ? <ReasoningBlock text={reasoning} /> : undefined,
        });
      } else if (event.type === "tool/call") {
        messages.push({
          id: `tool-call-${event.seq}`,
          role: "assistant",
          content: "",
          label: `${t("build.toolCall")} · ${String(event.data.name ?? "tool")}`,
          body: <ToolCallBody event={event} />,
        });
      } else if (event.type === "tool/result") {
        if (!eventText(event).trim()) continue;
        messages.push({
          id: `tool-result-${event.seq}`,
          role: "assistant",
          content: "",
          label: t("build.toolResult"),
          body: <ToolResultBody event={event} />,
        });
      } else if (event.type === "turn/end") {
        const reason = event.data?.reason as Record<string, unknown> | undefined;
        if (reason?.kind === "max-tokens") {
          if (dialogue) flushProcess();
          anchor(event);
          messages.push({
            id: `max-tokens-${event.seq}`,
            role: "assistant",
            content: "",
            label: t("build.failed"),
            body: <ErrorBody message={t("build.maxTokensEnded")} />,
          });
          continue;
        }
        const error = errorOf(event);
        if (error) {
          if (dialogue) flushProcess();
          anchor(event);
          messages.push({
            id: `error-${event.seq}`,
            role: "assistant",
            content: "",
            label: t("build.failed"),
            body: <ErrorBody message={error} />,
          });
        }
      } else {
        const error = errorOf(event);
        if (error) {
          if (dialogue) flushProcess();
          anchor(event);
          messages.push({
            id: `error-${event.seq}`,
            role: "assistant",
            content: "",
            label:
              event.type === "ametrine/interrupted"
                ? t("build.interrupted")
                : t("build.failed"),
            body: <ErrorBody message={error} />,
          });
        }
      }
    }
    const liveText = live.data?.text ?? "";
    const liveReasoning = live.data?.reasoning ?? "";
    if (liveText) {
      if (dialogue) flushProcess();
      groupAnchor = "live";
      messages.push({
        id: "live-assistant",
        role: "assistant",
        content: liveText,
        streaming: true,
        footer: liveReasoning ? <ReasoningBlock text={liveReasoning} live /> : undefined,
      });
    } else if (dialogue) {
      // 对话视图：运行中的思考/工具过程也收进一条可展开的过程卡，避免刷屏。
      if (processEvents.length > 0 || liveReasoning || busy) {
        flushProcess({ running: busy, liveReasoning: liveReasoning || undefined });
      }
    } else if (liveReasoning) {
      // 还没有正文时不要显示一个只有光标的空 Ametrine 气泡；直接展示思考块。
      messages.push({
        id: "live-reasoning",
        role: "assistant",
        content: "",
        label: t("build.thinking"),
        body: <ReasoningBlock text={liveReasoning} live />,
      });
    }
    return messages;
  }, [events, live.data, t, lastPromptEvent, lastPromptText, lastPromptRefs, busy, send, viewMode]);

  if (isPlugins) {
    return <PluginStudio />;
  }

  const buildUnbound = status.data ? status.data.build_bound === false : false;
  const buildDegraded = Boolean(status.data?.build_degraded);
  const degradedReason = status.data?.build_degraded_reason || t("build.buildDegraded");
  const problems: string[] = [];
  if (!ready) problems.push(status.data?.profile_error || t("build.runtimeMissing"));
  if (buildUnbound) problems.push(t("build.buildUnbound"));

  const banner = (
    <div className="space-y-2">
      {problems.length > 0 && (
        <div className="flex flex-wrap items-center gap-2 rounded-[--radius-lg] border border-amber-300/60 bg-amber-50/60 px-3 py-2 text-[11px] text-ink-muted dark:border-amber-500/30 dark:bg-amber-950/20">
          <WarningIcon className="h-4 w-4 shrink-0 text-amber-600 dark:text-amber-400" />
          <span className="min-w-0 flex-1">{problems.join(" · ")}</span>
          {user?.permissions?.includes("admin") && !ready && (
            <button
              type="button"
              className="a-btn a-btn-primary !py-1 text-[11px]"
              disabled={bootstrap.isPending}
              onClick={() => bootstrap.mutate()}
            >
              {t("build.bootstrap")}
            </button>
          )}
          {user?.permissions?.includes("admin") && buildUnbound && (
            <Link
              to="/admin/inference"
              className="a-btn a-btn-outline !py-1 text-[11px]"
            >
              {t("build.adminInference")}
            </Link>
          )}
        </div>
      )}
      {activeSession?.status === "interrupted" && (
        <div className="flex flex-wrap items-center gap-2 rounded-[--radius-lg] border border-amber-300/60 bg-amber-50/60 px-3 py-2 text-[11px] text-ink-muted dark:border-amber-500/30 dark:bg-amber-950/20">
          <WarningIcon className="h-4 w-4 shrink-0 text-amber-600 dark:text-amber-400" />
          <span className="min-w-0 flex-1">{t("build.interruptedHint")}</span>
          <button
            type="button"
            className="a-btn a-btn-primary !py-1 text-[11px]"
            disabled={continueTurn.isPending}
            onClick={() => continueTurn.mutate()}
          >
            {continueTurn.isPending ? t("build.continuing") : t("build.continueRun")}
          </button>
        </div>
      )}
      {send.isError && <ErrorNotice message={(send.error as Error).message} />}
      {runCommand.isError && (
        <ErrorNotice message={(runCommand.error as Error).message} />
      )}
      {continueTurn.isError && (
        <ErrorNotice message={(continueTurn.error as Error).message} />
      )}
      {respond.isError && <ErrorNotice message={(respond.error as Error).message} />}
      {saveSessionModel.isError && (
        <ErrorNotice
          message={t("build.modelSaveFailed", {
            msg: (saveSessionModel.error as Error).message,
          })}
        />
      )}
      {pending.map((interaction) => (
        <InteractionCard
          key={interaction.id}
          interaction={interaction}
          busy={respondingId === interaction.id}
          onRespond={(response) => respond.mutate({ interaction, response })}
        />
      ))}
    </div>
  );
  const hasBanner =
    problems.length > 0 ||
    activeSession?.status === "interrupted" ||
    send.isError ||
    runCommand.isError ||
    continueTurn.isError ||
    respond.isError ||
    saveSessionModel.isError ||
    pending.length > 0;

  const empty = !sessionId ? (
    <EmptyState
      icon={LayersIcon}
      title={t("build.emptyTitle")}
      description={t("build.emptyDesc")}
      aside={
        <div className="flex flex-wrap justify-center gap-2">
          <button
            type="button"
            className="a-btn a-btn-primary"
            disabled={create.isPending}
            onClick={() => createInWorkspace("build")}
          >
            {t("build.newSession")}
          </button>
          {isAdmin && (
            <button
              type="button"
              className="a-btn a-btn-ghost"
              disabled={create.isPending}
              onClick={() => createInWorkspace("creator")}
            >
              {t("build.creator")}
            </button>
          )}
        </div>
      }
    />
  ) : detail.isLoading ? (
    <Loading />
  ) : detail.isError ? (
    <ErrorState error={detail.error} onRetry={() => detail.refetch()} />
  ) : (
    <EmptyState
      icon={LayersIcon}
      title={t("build.noEvents")}
      description={t("build.emptyDesc")}
    />
  );

  const sendText = () =>
    input.trim() || (attachments.length ? t("chat.attachmentOnlyPrompt") : "");

  const submitComposer = (mode: "queue" | "steer") => {
    const text = sendText();
    if (!text) return;
    const command =
      attachments.length === 0 && contextRefs.length === 0 ? slashCommandOf(text) : null;
    if (command) {
      runCommand.mutate(command);
      return;
    }
    send.mutate({ text, mode, contextRefs });
  };

  const addContextRef = (ref: BuildContextRef, keepOpen = false) => {
    setContextRefs((current) => mergeContextRef(current, ref));
    if (keepOpen) return;
    setRefsModalOpen(false);
    setRefQuery("");
  };

  const removeContextRef = (index: number) => {
    setContextRefs((current) => current.filter((_, i) => i !== index));
  };

  const removeRootContextRefs = (rootId: string) => {
    setContextRefs((current) => pruneRootContextRefs(current, rootId));
  };

  const candidateList = candidateRefs(refCandidates.data);
  const selectedRefKeys = new Set(contextRefs.map(contextRefKey));
  const importDatabases = refCandidates.data?.databases ?? [];
  const effectiveImportDb =
    importDb || importDatabases[0]?.name || "";
  const importCollections = (refCandidates.data?.collections ?? []).filter(
    (item) => item.database_name === effectiveImportDb,
  );
  const effectiveImportCollection =
    (importCollections.some((item) => item.collection_name === importCollection)
      ? importCollection
      : importCollections[0]?.collection_name) || "";

  return (
    <div className="flex h-full flex-col bg-canvas">
      <header className="flex shrink-0 items-center gap-2 border-b border-line-subtle bg-surface px-4 py-2">
        <button
          type="button"
          className="inline-flex h-7 min-w-0 max-w-[13rem] shrink-0 items-center gap-1.5 rounded-full bg-surface-sunken px-2.5 text-[11px] font-medium text-ink transition-colors hover:bg-surface-hover"
          title={activeWorkspace?.root_path}
          onClick={() => setProjectOpen(true)}
        >
          <FolderIcon className="h-3.5 w-3.5 shrink-0 text-accent" />
          <span className="truncate">
            {activeWorkspace?.name ?? t("build.projectNone")}
          </span>
        </button>
        {activeSession && (
          <>
            <span aria-hidden className="h-4 w-px shrink-0 bg-line-subtle" />
            <StatusBadge tone={statusTone(activeSession.status)} dot>
              {t(statusLabelKey(activeSession.status))}
            </StatusBadge>
            <span
              className="min-w-0 flex-1 truncate text-[--text-sm] font-medium text-ink"
              title={activeSession.title}
            >
              {activeSession.title}
            </span>
          </>
        )}
        <div className={`${activeSession ? "" : "ms-auto "}flex shrink-0 items-center gap-1`}>
          {activeSession && (
            <div
              role="tablist"
              aria-label={t("build.viewMode")}
              className="inline-flex h-7 shrink-0 items-center rounded-full border border-line-subtle bg-surface-sunken p-0.5 text-[11px]"
            >
              {(["dialogue", "process"] as const).map((mode) => {
                const active = viewMode === mode;
                return (
                  <button
                    key={mode}
                    type="button"
                    role="tab"
                    aria-selected={active}
                    className={`h-6 rounded-full px-2.5 font-medium transition-ui ${
                      active
                        ? "bg-surface text-ink shadow-card"
                        : "text-ink-subtle hover:text-ink"
                    }`}
                    onClick={() => setViewMode(mode)}
                  >
                    {mode === "dialogue" ? t("build.viewDialogue") : t("build.viewProcess")}
                  </button>
                );
              })}
            </div>
          )}
          {activeWorkspace && (
            <button
              type="button"
              className="inline-flex h-7 shrink-0 items-center gap-1.5 rounded-full border border-line-subtle bg-surface px-2.5 text-[11px] text-ink-muted transition-colors hover:border-line-strong hover:text-ink"
              title={[
                paCheckpoint
                  ? t("build.paSessionCheckpoint", { summary: paCheckpoint.summary })
                  : "",
                paSync?.last_synced_at
                  ? t("build.paLastSynced", {
                      time: new Date(paSync.last_synced_at).toLocaleString(),
                    })
                  : "",
                t("build.paPanelHint"),
              ]
                .filter(Boolean)
                .join(" · ")}
              onClick={() => setPaPanelOpen(true)}
              data-testid="pa-sync-chip"
            >
              <SparkIcon className="h-3.5 w-3.5 shrink-0 text-accent" />
              <span className="truncate">
                {paRevision > 0
                  ? t("build.paContextRevision", { rev: paRevision })
                  : t("build.paContext")}
              </span>
              {paPendingSync > 0 ? (
                <span className="rounded-full bg-warning-soft px-1.5 py-0.5 text-[10px] font-medium text-warning">
                  {t("build.paSyncPending", { n: paPendingSync })}
                </span>
              ) : (
                <span
                  aria-hidden
                  className={`h-1.5 w-1.5 shrink-0 rounded-full ${
                    paSync?.last_synced_at ? "bg-success" : "bg-ink-subtle/40"
                  }`}
                />
              )}
            </button>
          )}
          {(activeSession || activeWorkspace) && (
            <div ref={headerMenuRef} className="relative">
              <button
                type="button"
                aria-label={t("build.moreActions")}
                title={t("build.moreActions")}
                aria-expanded={headerMenuOpen}
                aria-haspopup="menu"
                onClick={() => {
                  setHeaderMenuOpen((open) => !open);
                  setToolsMenuOpen(false);
                }}
                className={`inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-full text-ink-subtle transition-colors hover:bg-surface-sunken hover:text-ink ${
                  headerMenuOpen ? "bg-surface-sunken text-ink" : ""
                }`}
              >
                <MoreHorizontalIcon className="h-4 w-4" />
              </button>
              {headerMenuOpen && (
                <div
                  role="menu"
                  className="absolute right-0 top-full z-40 mt-1.5 w-64 rounded-[--radius-xl] border border-line bg-surface p-1.5 shadow-pop"
                >
                  <MenuRow
                    icon={LayersIcon}
                    label={t("build.workbenchLink")}
                    to="/dashboard/workbench"
                    onClick={() => setHeaderMenuOpen(false)}
                  />
                  {activeWorkspace && (
                    <MenuRow
                      icon={ShieldIcon}
                      label={t("build.permissions")}
                      detail={t(PERMISSION_PRESET_LABEL_KEY[activePreset])}
                      onClick={() => {
                        setHeaderMenuOpen(false);
                        openPermissions();
                      }}
                    />
                  )}
                  {activeSession && notifyPermission === "default" && (
                    <MenuRow
                      icon={BellIcon}
                      label={t("build.enableNotify")}
                      onClick={() => {
                        setHeaderMenuOpen(false);
                        void requestBrowserNotify();
                      }}
                    />
                  )}
                  {activeSession && (
                    <MenuRow
                      icon={RefreshIcon}
                      label={t("build.refresh")}
                      onClick={() => {
                        setHeaderMenuOpen(false);
                        void detail.refetch();
                      }}
                    />
                  )}
                  {isAdmin && (
                    <MenuRow
                      icon={PlusIcon}
                      label={t("build.creator")}
                      onClick={() => {
                        setHeaderMenuOpen(false);
                        createInWorkspace("creator");
                      }}
                    />
                  )}
                  {user?.permissions?.includes("admin") && (
                    <MenuRow
                      icon={SettingsIcon}
                      label={t("build.pluginsLink")}
                      to="/build/plugins"
                      onClick={() => setHeaderMenuOpen(false)}
                    />
                  )}
                  {buildDegraded && (
                    <div className="mx-1 my-1 rounded-[--radius-md] border border-warning-border bg-warning-soft px-2 py-1.5 text-[10px] leading-relaxed text-warning">
                      <p className="flex items-center gap-1.5 font-medium">
                        <WarningIcon className="h-3 w-3 shrink-0" />
                        {t("build.modelDegradedBadge")}
                      </p>
                      <p className="mt-0.5 text-ink-muted">{degradedReason}</p>
                      {user?.permissions?.includes("admin") && (
                        <Link
                          to="/admin/inference"
                          onClick={() => setHeaderMenuOpen(false)}
                          className="mt-1 inline-block text-accent-ink hover:underline"
                        >
                          {t("build.adminInference")}
                        </Link>
                      )}
                    </div>
                  )}
                  {activeSession && (
                    <>
                      <div className="my-1 h-px bg-line-subtle" />
                      <MenuRow
                        icon={TrashIcon}
                        label={t("nav.deleteSession", {
                          title: activeSession.title || activeSession.id.slice(0, 8),
                        })}
                        danger
                        onClick={() => {
                          setHeaderMenuOpen(false);
                          void (async () => {
                            const ok = await confirm({
                              title: t("nav.deleteSession", {
                                title:
                                  activeSession.title ||
                                  activeSession.id.slice(0, 8),
                              }),
                              tone: "danger",
                            });
                            if (ok) remove.mutate();
                          })();
                        }}
                      />
                    </>
                  )}
                </div>
              )}
            </div>
          )}
        </div>
      </header>
      <MessageList
        messages={transcript}
        empty={empty}
        banner={hasBanner ? banner : undefined}
        hasMore={hasOlder}
        loadingMore={loadingOlder}
        loadMoreLabel={t("build.loadOlder")}
        loadingMoreLabel={t("build.loadingOlder")}
        onLoadMore={() => void loadOlder()}
        fileLinks={fileLinks}
      />
      <Composer
        value={input}
        onChange={setInput}
        onSubmit={() => submitComposer("queue")}
        onBusySubmit={busy ? () => submitComposer(sendMode) : undefined}
        busySubmitLabel={
          busy
            ? sendMode === "steer"
              ? t("build.modeSteer")
              : t("build.modeQueue")
            : undefined
        }
        onSlash={
          activeSession && !busy ? () => setSlashOpen((open) => !open) : undefined
        }
        onMention={activeSession ? () => setRefsModalOpen(true) : undefined}
        onStop={busy ? () => cancel.mutate() : undefined}
        busy={!!busy}
        disabled={!activeSession}
        placeholder={activeSession ? t("build.composerPlaceholder") : t("build.needSession")}
        studio
        attachments={
          <>
            {slashOpen && activeSession && !busy && (
              <div className="mb-1.5 flex flex-wrap items-center gap-1.5 rounded-[--radius-md] border border-line-subtle bg-surface-sunken px-2 py-1.5">
                <span className="text-[10px] font-medium text-ink-subtle">
                  {t("build.commands")}
                </span>
                <button
                  type="button"
                  className="a-btn a-btn-outline !px-2 !py-0.5 text-[11px]"
                  disabled={runCommand.isPending}
                  onClick={() => runCommand.mutate("/compact")}
                >
                  {t("build.cmdCompact")}
                </button>
                <button
                  type="button"
                  className="a-btn a-btn-outline !px-2 !py-0.5 text-[11px]"
                  onClick={() => {
                    setInput("/plan ");
                    setSlashOpen(false);
                  }}
                >
                  {t("build.cmdPlan")}
                </button>
                <button
                  type="button"
                  className="a-btn a-btn-outline !px-2 !py-0.5 text-[11px]"
                  onClick={() => {
                    setInput("/goal ");
                    setSlashOpen(false);
                  }}
                >
                  {t("build.cmdGoal")}
                </button>
              </div>
            )}
            <ContextRefChips refs={contextRefs} onRemove={removeContextRef} />
            <AttachmentChips
              items={attachments}
              uploading={uploading}
              onRemove={removeAttachment}
            />
          </>
        }
        attachmentsReady={attachments.length > 0}
        onAttachFiles={(files) => void addFiles(files)}
        attachBusy={uploading > 0}
        right={
          busy && activeSession ? (
            <select
              className="a-input !h-9 !w-auto !rounded-full !py-0 !text-[11px]"
              aria-label={t("build.busySendMode")}
              title={t("build.busySendMode")}
              value={sendMode}
              onChange={(event) =>
                setSendMode(event.target.value === "steer" ? "steer" : "queue")
              }
            >
              <option value="queue">{t("build.modeQueue")}</option>
              <option value="steer">{t("build.modeSteer")}</option>
            </select>
          ) : undefined
        }
        footer={
          <>
            <div className="flex min-w-0 items-center gap-1">
              {activeSession && (
                <>
                  <ToolbarButton
                    icon={AtSignIcon}
                    label={t("build.refsAdd")}
                    count={contextRefs.length || undefined}
                    active={contextRefs.length > 0}
                    onClick={() => setRefsModalOpen(true)}
                  />
                  <div ref={toolsMenuRef} className="relative">
                    <button
                      type="button"
                      aria-haspopup="menu"
                      aria-expanded={toolsMenuOpen}
                      onClick={() => {
                        setToolsMenuOpen((open) => !open);
                        setHeaderMenuOpen(false);
                      }}
                      className={`inline-flex h-7 shrink-0 items-center gap-1.5 rounded-full px-2 text-[11px] font-medium transition-colors ${
                        toolsMenuOpen || slashOpen
                          ? "bg-accent-soft text-accent-ink"
                          : "text-ink-muted hover:bg-surface-sunken hover:text-ink"
                      }`}
                    >
                      <PlusIcon className="h-3.5 w-3.5 shrink-0" />
                      <span>{t("build.tools")}</span>
                      <ChevronDownIcon
                        className={`h-3 w-3 shrink-0 text-ink-subtle transition-transform ${
                          toolsMenuOpen ? "rotate-180" : ""
                        }`}
                      />
                      {runningBackgroundJobs > 0 && (
                        <span
                          aria-hidden
                          className="h-1.5 w-1.5 shrink-0 rounded-full bg-warning"
                        />
                      )}
                    </button>
                    {toolsMenuOpen && (
                      <div
                        role="menu"
                        className="absolute bottom-full left-0 z-30 mb-1.5 w-56 rounded-[--radius-xl] border border-line bg-surface p-1.5 shadow-pop"
                      >
                        <MenuRow
                          icon={FileIcon}
                          label={t("build.files")}
                          onClick={() => {
                            setToolsMenuOpen(false);
                            setSelectedFilePath(null);
                            setFilesOpen(true);
                          }}
                        />
                        {activeWorkspace && (
                          <MenuRow
                            icon={GitBranchIcon}
                            label={t("build.changes")}
                            onClick={() => {
                              setToolsMenuOpen(false);
                              setDiffPath(null);
                              setGitOpen(true);
                            }}
                          />
                        )}
                        <MenuRow
                          icon={PackageIcon}
                          label={t("build.artifacts")}
                          detail={String(artifacts.length)}
                          onClick={() => {
                            setToolsMenuOpen(false);
                            setArtifactsOpen(true);
                          }}
                        />
                        {backgroundJobs.length > 0 && (
                          <MenuRow
                            icon={ClockIcon}
                            label={t("build.jobs")}
                            detail={`${runningBackgroundJobs}/${backgroundJobs.length}`}
                            onClick={() => {
                              setToolsMenuOpen(false);
                              setJobsOpen(true);
                            }}
                          />
                        )}
                        <MenuRow
                          icon={TerminalIcon}
                          label={t("build.commands")}
                          onClick={() => {
                            setToolsMenuOpen(false);
                            setSlashOpen((open) => !open);
                          }}
                        />
                      </div>
                    )}
                  </div>
                </>
              )}
            </div>
            <div className="ms-auto flex min-w-0 items-center gap-1.5">
              {activeSession && (
                <>
                  {contextUsage && (
                    <ContextMeter
                      used={contextUsage.used}
                      window={contextUsage.window}
                      percent={contextUsage.percent}
                      title={t("build.contextUsageTitle", {
                        model: contextUsage.model || activeSession.model || "—",
                      })}
                    />
                  )}
                  <PillSelect
                    icon={
                      selectedModelOption?.degraded ? WarningIcon : SparkIcon
                    }
                    iconClassName={
                      selectedModelOption?.degraded ? "text-warning" : "text-accent"
                    }
                    label={t("build.modelSelect")}
                    title={
                      selectedModelOption
                        ? `${buildModelMetaLabel(selectedModelOption.metadata)}${
                            selectedModelOption.degraded
                              ? ` · ${selectedModelOption.degraded_reason}`
                              : ""
                          }`
                        : undefined
                    }
                    value={selectedModelValue}
                    disabled={modelSwitchDisabled || modelOptions.length === 0}
                    onChange={(value) =>
                      saveSessionModel.mutate({
                        id: activeSession.id,
                        model: value,
                        variant: "",
                      })
                    }
                  >
                    {modelOptions.length === 0 ? (
                      <option value={selectedModelValue}>
                        {selectedModelValue || t("build.modelNone")}
                      </option>
                    ) : (
                      modelOptions.map((option) => (
                        <option key={option.id} value={option.id}>
                          {option.id}
                          {option.provider_name ? ` · ${option.provider_name}` : ""}
                          {option.degraded ? ` · ${t("build.modelDegradedBadge")}` : ""}
                        </option>
                      ))
                    )}
                  </PillSelect>
                  {hasModelVariants ? (
                    <PillSelect
                      icon={LayersIcon}
                      label={t("build.variantSelect")}
                      value={activeSession.variant || ""}
                      disabled={modelSwitchDisabled}
                      onChange={(value) =>
                        saveSessionModel.mutate({
                          id: activeSession.id,
                          variant: value,
                        })
                      }
                    >
                      <option value="">
                        {selectedModelOption?.default_variant
                          ? t("build.variantDefaultNamed", {
                              name: selectedModelOption.default_variant,
                            })
                          : t("build.variantDefault")}
                      </option>
                      {modelVariants.map((variant) => (
                        <option key={variant.id} value={variant.id}>
                          {variant.id}
                          {variant.reasoning_effort &&
                          variant.reasoning_effort !== variant.id
                            ? ` · ${variant.reasoning_effort}`
                            : ""}
                        </option>
                      ))}
                    </PillSelect>
                  ) : (
                    <PillSelect
                      icon={GaugeIcon}
                      label={t("build.effortSelect")}
                      value={activeSession.reasoning_effort || ""}
                      disabled={modelSwitchDisabled}
                      onChange={(value) =>
                        saveSessionModel.mutate({
                          id: activeSession.id,
                          reasoning_effort: value,
                        })
                      }
                    >
                      {effortOptions.map((effort) => (
                        <option key={effort} value={effort}>
                          {effort
                            ? t(EFFORT_LABEL_KEY[effort] ?? "build.effortSelect")
                            : t("build.effortDefault")}
                        </option>
                      ))}
                    </PillSelect>
                  )}
                </>
              )}
            </div>
          </>
        }
      />

      <Modal
        open={artifactsOpen}
        onClose={() => setArtifactsOpen(false)}
        title={t("build.artifacts")}
        description={activeSession?.title}
        width="max-w-2xl"
      >
        <div className="max-h-[60vh] space-y-4 overflow-y-auto">
          {artifacts.length === 0 ? (
            <p className="text-[11px] text-ink-subtle">{t("build.noArtifacts")}</p>
          ) : (
            <ul className="divide-y divide-line-subtle rounded-[--radius-md] border border-line-subtle">
              {artifacts.map((artifact) => (
                <li key={artifact.id} className="px-3 py-2">
                  <div className="flex items-start gap-2">
                    <div className="min-w-0 flex-1">
                      <div className="truncate text-[11px] font-medium text-ink">
                        {artifact.path}
                      </div>
                      <div className="mt-0.5 text-[10px] text-ink-subtle">
                        {artifact.kind} · {formatBytes(artifact.size)}
                        {artifact.kb_document_id ? (
                          <span className="ml-2 text-success">
                            · {t("build.importedKb")}
                          </span>
                        ) : null}
                      </div>
                    </div>
                    <div className="flex shrink-0 items-start gap-1.5">
                      {activeSession && (
                        <button
                          type="button"
                          className="a-btn a-btn-outline !py-0.5 text-[10px]"
                          aria-expanded={versionsArtifactId === artifact.id}
                          onClick={() =>
                            setVersionsArtifactId((current) =>
                              current === artifact.id ? null : artifact.id,
                            )
                          }
                        >
                          {t("build.versions")}
                        </button>
                      )}
                      {activeSession && (
                        <ArtifactFinderButton
                          sessionId={activeSession.id}
                          artifact={artifact}
                        />
                      )}
                      <button
                        type="button"
                        className="a-btn a-btn-outline !py-0.5 text-[10px]"
                        disabled={!!artifact.kb_document_id}
                        onClick={() => {
                          setImportArtifact(artifact);
                          setImportDb("");
                          setImportCollection("");
                          setImportConfirm(false);
                        }}
                      >
                        {t("build.importKb")}
                      </button>
                    </div>
                  </div>
                  {activeSession && versionsArtifactId === artifact.id && (
                    <ArtifactVersions
                      sessionId={activeSession.id}
                      artifact={artifact}
                      onChanged={refreshArtifacts}
                    />
                  )}
                </li>
              ))}
            </ul>
          )}
          {activeSession && (
            <ArtifactTrash
              sessionId={activeSession.id}
              trash={trash}
              onChanged={refreshArtifacts}
            />
          )}
          <div>
            <h3 className="a-section-title mb-1.5">{t("build.runs")}</h3>
            {runs.length === 0 ? (
              <p className="text-[11px] text-ink-subtle">—</p>
            ) : (
              <ul className="divide-y divide-line-subtle rounded-[--radius-md] border border-line-subtle">
                {runs.map((run) => (
                  <li key={run.id} className="px-3 py-2 text-[11px]">
                    <div className="flex items-center gap-2">
                      <StatusBadge
                        tone={run.status === "done" ? "success" : run.status === "running" ? "accent" : "danger"}
                      >
                        {run.status}
                      </StatusBadge>
                      <span className="text-[10px] text-ink-subtle">
                        {run.started_at ? new Date(run.started_at).toLocaleString() : ""}
                      </span>
                    </div>
                    {run.error && <p className="mt-1 text-[10px] text-danger">{run.error}</p>}
                  </li>
                ))}
              </ul>
            )}
          </div>
          {interactions.length > 0 && (
            <div>
              <h3 className="a-section-title mb-1.5">{t("build.interactionHistory")}</h3>
              <ul className="divide-y divide-line-subtle rounded-[--radius-md] border border-line-subtle">
                {interactions.map((item) => (
                  <li key={item.id} className="px-3 py-2 text-[11px]">
                    <div className="flex flex-wrap items-center gap-2">
                      <StatusBadge
                        tone={
                          item.status === "pending"
                            ? "warning"
                            : item.status === "answered"
                              ? "success"
                              : "neutral"
                        }
                      >
                        {item.status}
                      </StatusBadge>
                      <span className="text-ink">{item.kind}</span>
                      <span className="text-[10px] text-ink-subtle">
                        {item.created_at ? new Date(item.created_at).toLocaleString() : ""}
                      </span>
                    </div>
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
      </Modal>

      <Modal
        open={jobsOpen}
        onClose={() => setJobsOpen(false)}
        title={t("build.jobs")}
        description={activeSession?.title}
        width="max-w-2xl"
      >
        <div className="max-h-[60vh] space-y-2 overflow-y-auto">
          {killJob.isError && <ErrorNotice message={(killJob.error as Error).message} />}
          {backgroundJobs.length === 0 ? (
            <p className="text-[11px] text-ink-subtle">{t("build.noJobs")}</p>
          ) : (
            <ul className="divide-y divide-line-subtle rounded-[--radius-md] border border-line-subtle">
              {backgroundJobs.map((job) => {
                const running = isBackgroundJobRunning(job);
                return (
                  <li key={job.id} className="px-3 py-2 text-[11px]">
                    <div className="flex flex-wrap items-center gap-2">
                      <StatusBadge tone={running ? "accent" : "neutral"}>
                        {job.status}
                      </StatusBadge>
                      <span className="font-mono text-[10px] text-ink-subtle">{job.kind}</span>
                      <span className="min-w-0 flex-1 truncate text-ink">{job.label}</span>
                      {running && (
                        <button
                          type="button"
                          className="a-btn a-btn-outline !py-0.5 text-[11px] text-danger"
                          disabled={killJob.isPending}
                          onClick={() => killJob.mutate(job.id)}
                        >
                          {t("build.stopJob")}
                        </button>
                      )}
                    </div>
                    <div className="mt-1 flex flex-wrap items-center gap-2 font-mono text-[10px] text-ink-subtle">
                      <span>{job.id}</span>
                      {job.detail && <span className="text-ink-muted">{job.detail}</span>}
                    </div>
                  </li>
                );
              })}
            </ul>
          )}
        </div>
      </Modal>

      <Modal
        open={projectOpen}
        onClose={() => setProjectOpen(false)}
        title={t("build.projectSwitch")}
        description={t("build.projectHint")}
        width="max-w-2xl"
      >
        <div className="max-h-[60vh] space-y-4 overflow-y-auto">
          {activeWorkspace && paBriefPreview.data && (
            <details
              className="rounded-[--radius-md] border border-line-subtle bg-surface-sunken px-3 py-2 text-[11px] text-ink-muted"
              data-testid="new-session-brief-preview"
            >
              <summary className="cursor-pointer select-none hover:text-ink">
                {t("build.newSessionBriefPreview", {
                  rev: paBriefPreview.data.revision,
                })}
              </summary>
              <pre className="mt-1.5 max-h-40 overflow-auto whitespace-pre-wrap rounded-[--radius-md] bg-surface px-2.5 py-2 font-mono text-[10px] leading-relaxed">
                {paBriefPreview.data.enabled
                  ? paBriefPreview.data.text || t("pa.projectBriefEmpty")
                  : t("pa.projectBriefDisabled")}
              </pre>
            </details>
          )}
          <div>
            <div className="mb-1.5 flex flex-wrap items-center gap-2">
              <h3 className="a-section-title">{t("build.projects")}</h3>
              {projectList.length > 0 && (
                <input
                  className="a-input min-w-[10rem] flex-1 !py-1 text-[11px]"
                  aria-label={t("build.projectSearch")}
                  placeholder={t("build.projectSearch")}
                  value={projectFilter}
                  onChange={(event) => setProjectFilter(event.target.value)}
                />
              )}
            </div>
            {projectList.length === 0 ? (
              <p className="text-[11px] text-ink-subtle">{t("build.projectEmpty")}</p>
            ) : visibleProjects.length === 0 ? (
              <p className="text-[11px] text-ink-subtle">{t("build.projectNoMatch")}</p>
            ) : (
              <ul className="divide-y divide-line-subtle rounded-[--radius-md] border border-line-subtle">
                {visibleProjects.map((project) => {
                  const active = project.id === activeWorkspace?.id;
                  return (
                    <li key={project.id} className="px-3 py-2">
                      <div className="flex flex-wrap items-center gap-2">
                        <div className="min-w-0 flex-1">
                          <p className="truncate text-[--text-sm] text-ink">
                            {project.name}
                            {active && (
                              <span className="ml-2 inline-flex align-middle">
                                <StatusBadge tone="accent">
                                  {t("build.projectCurrent")}
                                </StatusBadge>
                              </span>
                            )}
                            {project.managed && (
                              <span className="ml-1 inline-flex align-middle">
                                <StatusBadge tone="neutral">
                                  {t("build.projectManaged")}
                                </StatusBadge>
                              </span>
                            )}
                            {project.shared && (
                              <span className="ml-1 inline-flex align-middle">
                                <StatusBadge tone="accent">
                                  {t("build.projectShared")} ·{" "}
                                  {t(WORKSPACE_ACCESS_KEY[project.access ?? "read"] ?? "admin.acl.relation.read")}
                                </StatusBadge>
                              </span>
                            )}
                          </p>
                          <p
                            className="mt-0.5 truncate font-mono text-[10px] text-ink-subtle"
                            title={project.root_path}
                          >
                            {project.root_path}
                          </p>
                          <p className="mt-0.5 truncate text-[10px] text-ink-subtle">
                            {t(PERMISSION_PRESET_LABEL_KEY[presetFromForm(capabilityFormFrom(project.capabilities))])}
                          </p>
                        </div>
                        {project.can_manage !== false && (
                          <button
                            type="button"
                            className="a-btn a-btn-ghost !py-1 text-[11px]"
                            onClick={() => openProjectSettings(project)}
                          >
                            {t("build.capsProjectSettings")}
                          </button>
                        )}
                        <button
                          type="button"
                          className="a-btn a-btn-outline !py-1 text-[11px]"
                          onClick={() => switchProject(project)}
                          disabled={active}
                        >
                          {t("build.projectSelect")}
                        </button>
                        <button
                          type="button"
                          className="a-btn a-btn-primary !py-1 text-[11px]"
                          disabled={create.isPending || project.can_write === false}
                          onClick={() => createInWorkspace("build", project.id)}
                        >
                          {t("build.projectUseNewSession")}
                        </button>
                      </div>
                    </li>
                  );
                })}
              </ul>
            )}
            {visibleArchivedProjects.length > 0 && (
              <div className="mt-3">
                <h3 className="a-section-title mb-1.5">
                  {t("build.projectArchivedSection")}
                </h3>
                <ul className="divide-y divide-line-subtle rounded-[--radius-md] border border-line-subtle">
                  {visibleArchivedProjects.map((project) => (
                    <li key={project.id} className="flex items-center gap-2 px-3 py-2">
                      <div className="min-w-0 flex-1">
                        <p className="truncate text-[--text-sm] text-ink-muted">
                          {project.name}
                          <span className="ml-2 inline-flex align-middle">
                            <StatusBadge tone="neutral">
                              {t("build.projectArchived")}
                            </StatusBadge>
                          </span>
                        </p>
                        <p
                          className="mt-0.5 truncate font-mono text-[10px] text-ink-subtle"
                          title={project.root_path}
                        >
                          {project.root_path}
                        </p>
                      </div>
                      {project.can_manage !== false && (
                        <button
                          type="button"
                          className="a-btn a-btn-ghost !py-1 text-[11px]"
                          onClick={() => openProjectSettings(project)}
                        >
                          {t("build.capsProjectSettings")}
                        </button>
                      )}
                    </li>
                  ))}
                </ul>
              </div>
            )}
          </div>
          <div className="rounded-[--radius-md] border border-line-subtle p-3">
            <h3 className="a-section-title mb-2">{t("build.newProject")}</h3>
            <div className="flex flex-col gap-2">
              <input
                className="a-input"
                placeholder={t("build.projectName")}
                value={newProjectName}
                onChange={(event) => setNewProjectName(event.target.value)}
              />
              <input
                className="a-input font-mono text-[11px]"
                placeholder={t("build.projectPath")}
                value={newProjectPath}
                onChange={(event) => setNewProjectPath(event.target.value)}
              />
              <p className="text-[11px] text-ink-subtle">{t("build.projectPathHint")}</p>
              <p className="truncate text-[11px] text-ink-subtle">
                {t("build.projectRoots", {
                  roots: formatProjectRoots(projectRoots.data?.roots ?? []),
                })}
              </p>
              {createProject.isError && (
                <ErrorNotice message={(createProject.error as Error).message} />
              )}
              <div className="flex justify-end">
                <button
                  type="button"
                  className="a-btn a-btn-primary"
                  disabled={
                    createProject.isPending ||
                    (!newProjectName.trim() && !newProjectPath.trim())
                  }
                  onClick={() =>
                    createProject.mutate({
                      name: newProjectName,
                      path: newProjectPath,
                    })
                  }
                >
                  {t("build.projectCreate")}
                </button>
              </div>
            </div>
          </div>
        </div>
      </Modal>

      <Modal
        open={settingsProject !== null}
        onClose={() => setSettingsProject(null)}
        title={t("build.capsProjectSettings")}
        description={
          settingsProject ? `${settingsProject.name} · ${settingsProject.root_path}` : ""
        }
        width="max-w-lg"
        footer={
          <div className="flex justify-end gap-2">
            <button
              type="button"
              className="a-btn a-btn-outline"
              onClick={() => setSettingsProject(null)}
            >
              {t("build.projectCancel")}
            </button>
            <button
              type="button"
              className="a-btn a-btn-primary"
              disabled={saveProjectCaps.isPending || Boolean(settingsProject?.archived)}
              onClick={() => void submitProjectCaps()}
            >
              {saveProjectCaps.isPending ? t("build.capsSaving") : t("build.capsSave")}
            </button>
          </div>
        }
      >
        <div className="flex flex-col gap-3">
          {settingsProject && (
            <div className="rounded-[--radius-md] border border-line-subtle p-3">
              <p className="text-[--text-sm] font-medium text-ink">
                {t("build.projectLifecycleTitle")}
              </p>
              <p className="mt-0.5 text-[11px] leading-relaxed text-ink-subtle">
                {settingsProject.archived
                  ? t("build.projectRestoreHint")
                  : t("build.projectArchiveHint")}
              </p>
              <div className="mt-2 flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  className="a-btn a-btn-outline !py-1 text-[11px]"
                  disabled={setProjectArchived.isPending}
                  onClick={() => void submitProjectArchive()}
                >
                  {setProjectArchived.isPending
                    ? t("build.capsSaving")
                    : settingsProject.archived
                      ? t("build.projectRestore")
                      : t("build.projectArchive")}
                </button>
                {settingsProject.can_delete !== false && (
                  <>
                    <label className="flex items-center gap-1.5 text-[11px] text-ink-muted">
                      <input
                        type="checkbox"
                        checked={deleteProjectFiles}
                        onChange={(event) => setDeleteProjectFiles(event.target.checked)}
                      />
                      {t("build.projectDeleteFiles")}
                    </label>
                    <button
                      type="button"
                      className="a-btn a-btn-ghost !py-1 text-[11px] text-danger"
                      disabled={deleteProject.isPending}
                      onClick={() => void submitProjectDelete()}
                    >
                      {deleteProject.isPending
                        ? t("build.capsSaving")
                        : t("build.projectDelete")}
                    </button>
                  </>
                )}
              </div>
              {setProjectArchived.isError && (
                <ErrorNotice message={(setProjectArchived.error as Error).message} />
              )}
              {deleteProject.isError && (
                <ErrorNotice message={(deleteProject.error as Error).message} />
              )}
            </div>
          )}
          {settingsProject &&
            settingsProject.tenant_id != null &&
            settingsProject.can_manage !== false && (
              <div className="flex flex-wrap items-center justify-between gap-2 rounded-[--radius-md] border border-line-subtle p-3">
                <div className="min-w-0">
                  <p className="text-[--text-sm] font-medium text-ink">
                    {t("build.projectAccessTitle")}
                  </p>
                  <p className="mt-0.5 text-[11px] leading-relaxed text-ink-subtle">
                    {t("build.projectAccessHint")}
                  </p>
                </div>
                <AclButton
                  resourceType="workspace"
                  resourceId={settingsProject.id}
                  title={settingsProject.name}
                  className="a-btn a-btn-outline !py-1 text-[11px]"
                />
              </div>
            )}
          <div className="flex items-end gap-2">
            <label className="block flex-1 text-[11px] text-ink-subtle">
              {t("build.projectName")}
              <input
                className="a-input mt-1"
                aria-label={t("build.projectName")}
                value={editProjectName}
                maxLength={120}
                onChange={(event) => setEditProjectName(event.target.value)}
              />
            </label>
            <button
              type="button"
              className="a-btn a-btn-outline !py-1 text-[11px]"
              disabled={
                renameProject.isPending ||
                !editProjectName.trim() ||
                editProjectName.trim() === settingsProject?.name
              }
              onClick={() => {
                if (!settingsProject) return;
                renameProject.mutate({
                  id: settingsProject.id,
                  name: editProjectName,
                });
              }}
            >
              {renameProject.isPending ? t("build.capsSaving") : t("build.projectRename")}
            </button>
          </div>
          {renameProject.isError && (
            <ErrorNotice message={(renameProject.error as Error).message} />
          )}
          <BuildPermissionEditor value={capForm} onChange={setCapForm} />
          <p className="text-[11px] text-ink-subtle">{t("build.capsDesc")}</p>
          {saveProjectCaps.isError && (
            <ErrorNotice message={(saveProjectCaps.error as Error).message} />
          )}
        </div>
      </Modal>

      {permissionsModal && (
        <BuildPermissionsModal
          key={`${permissionsModal.workspace.id}:${permissionsModal.session?.id ?? "no-session"}:${permissionsModal.scope}`}
          open
          onClose={() => setPermissionsModal(null)}
          workspace={permissionsModal.workspace}
          session={permissionsModal.session}
          initialScope={permissionsModal.scope}
        />
      )}

      {filesOpen && (
        <WorkspaceFilesModal
          open
          onClose={() => setFilesOpen(false)}
          workspaceId={activeWorkspaceId}
          workspaceRoot={activeWorkspace?.root_path}
          selectedPath={selectedFilePath}
          onSelectPath={setSelectedFilePath}
        />
      )}

      <Modal
        open={gitOpen}
        onClose={() => setGitOpen(false)}
        title={t("build.changes")}
        description={activeWorkspace?.root_path}
        width="max-w-5xl"
      >
        <div className="max-h-[65vh] space-y-3 overflow-y-auto">
          {gitStatus.isLoading && (
            <p className="text-[11px] text-ink-subtle">{t("common.loading")}</p>
          )}
          {gitStatus.isError && (
            <ErrorNotice message={(gitStatus.error as Error).message} />
          )}
          {commitGit.isError && (
            <ErrorNotice message={(commitGit.error as Error).message} />
          )}
          {gitStatus.data && !gitStatus.data.is_repo && (
            <p className="text-[11px] text-ink-subtle">{t("build.gitNotRepo")}</p>
          )}
          {gitStatus.data?.is_repo && (
            <div className="grid gap-3 md:grid-cols-[18rem_1fr]">
              <div className="space-y-3">
                <div className="rounded-[--radius-md] border border-line-subtle p-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <StatusBadge tone={gitStatus.data.dirty ? "warning" : "success"}>
                      {gitStatus.data.dirty
                        ? t("build.gitDirty")
                        : t("build.gitClean")}
                    </StatusBadge>
                    <span className="font-mono text-[10px] text-ink-subtle">
                      {t("build.gitBranch", {
                        branch: gitStatus.data.branch || "HEAD",
                      })}
                    </span>
                  </div>
                  {gitStatus.data.files.length === 0 ? (
                    <p className="mt-2 text-[11px] text-ink-subtle">
                      {t("build.noChanges")}
                    </p>
                  ) : (
                    <ul className="mt-2 space-y-0.5">
                      <li>
                        <button
                          type="button"
                          className="w-full rounded-[--radius-sm] px-1.5 py-0.5 text-left text-[11px] text-ink-muted hover:bg-surface-sunken"
                          onClick={() => setDiffPath("")}
                        >
                          {t("build.viewAllDiff")}
                        </button>
                      </li>
                      {gitStatus.data.files.map((file) => (
                        <li key={`${file.status}-${file.path}`}>
                          <button
                            type="button"
                            className={`flex w-full items-center gap-1.5 rounded-[--radius-sm] px-1.5 py-0.5 text-left font-mono text-[11px] hover:bg-surface-sunken ${
                              diffPath === file.path ? "bg-surface-sunken" : ""
                            }`}
                            onClick={() => setDiffPath(file.path)}
                          >
                            <StatusBadge tone={gitStatusTone(file.status)}>
                              {file.status}
                            </StatusBadge>
                            <span className="min-w-0 flex-1 truncate">{file.path}</span>
                          </button>
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
                <div className="rounded-[--radius-md] border border-line-subtle p-2">
                  <h3 className="a-section-title mb-1.5">{t("build.commitLog")}</h3>
                  {gitStatus.data.log.length === 0 ? (
                    <p className="text-[11px] text-ink-subtle">—</p>
                  ) : (
                    <ul className="space-y-1.5">
                      {gitStatus.data.log.map((entry) => (
                        <li key={entry.hash} className="text-[10px] text-ink-muted">
                          <span className="font-mono text-ink-subtle">{entry.hash}</span>{" "}
                          {entry.subject}
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              </div>
              <div className="space-y-3">
                <div className="rounded-[--radius-md] border border-line-subtle bg-surface-sunken p-3">
                  {diffPath === null ? (
                    <p className="text-[11px] text-ink-subtle">{t("build.diffHint")}</p>
                  ) : gitDiff.isLoading ? (
                    <p className="text-[11px] text-ink-subtle">{t("common.loading")}</p>
                  ) : gitDiff.isError ? (
                    <ErrorNotice message={(gitDiff.error as Error).message} />
                  ) : gitDiff.data?.binary ? (
                    <p className="text-[11px] text-ink-subtle">{t("build.diffBinary")}</p>
                  ) : (
                    <pre className="max-h-[38vh] overflow-auto whitespace-pre-wrap break-words font-mono text-[11px] leading-relaxed text-ink">
                      {gitDiff.data?.diff || "—"}
                    </pre>
                  )}
                </div>
                <div className="rounded-[--radius-md] border border-line-subtle p-3">
                  <textarea
                    className="a-input min-h-[4rem]"
                    placeholder={t("build.commitPlaceholder")}
                    value={commitMessage}
                    onChange={(event) => setCommitMessage(event.target.value)}
                  />
                  <div className="mt-2 flex justify-end">
                    <button
                      type="button"
                      className="a-btn a-btn-primary !py-1 text-[11px]"
                      disabled={
                        !commitMessage.trim() ||
                        commitGit.isPending ||
                        !gitStatus.data.dirty
                      }
                      onClick={async () => {
                        const message = commitMessage.trim();
                        const ok = await confirm({
                          title: t("build.commitConfirmTitle"),
                          message: t("build.commitConfirmMessage", {
                            branch: gitStatus.data?.branch || "HEAD",
                            message,
                          }),
                          confirmLabel: t("build.commitConfirm"),
                          tone: "accent",
                        });
                        if (ok) commitGit.mutate(message);
                      }}
                    >
                      {commitGit.isPending
                        ? t("build.committing")
                        : t("build.commitConfirm")}
                    </button>
                  </div>
                </div>
              </div>
            </div>
          )}
        </div>
      </Modal>

      <Modal
        open={refsModalOpen}
        onClose={() => {
          setRefsModalOpen(false);
          setRefQuery("");
        }}
        title={t("build.refsTitle")}
        description={t("build.refsPickHint")}
        width="max-w-2xl"
        footer={
          <div className="flex justify-end">
            <button
              type="button"
              className="a-btn a-btn-primary !py-1 text-[11px]"
              onClick={() => {
                setRefsModalOpen(false);
                setRefQuery("");
              }}
            >
              {t("build.refsDone")}
            </button>
          </div>
        }
      >
        <div className="space-y-3">
          <input
            className="a-input"
            placeholder={t("build.refsSearch")}
            value={refQuery}
            onChange={(event) => setRefQuery(event.target.value)}
          />
          <p className="text-[10px] leading-relaxed text-ink-subtle">
            {t("build.refsBudgetHint")}
          </p>
          {contextRefs.length > 0 && (
            <ContextRefChips refs={contextRefs} onRemove={removeContextRef} />
          )}
          <div className="border-t border-line-subtle pt-3">
            <LocalRefsPicker
              contextRefs={contextRefs}
              onAdd={(ref) => addContextRef(ref, true)}
              onRemoveRootRefs={removeRootContextRefs}
            />
          </div>
          <div className="max-h-[55vh] space-y-3 overflow-y-auto">
            {refCandidates.isLoading && (
              <p className="text-[11px] text-ink-subtle">{t("common.loading")}</p>
            )}
            {refCandidates.isError && (
              <ErrorNotice message={(refCandidates.error as Error).message} />
            )}
            {[
              { title: t("build.refsKbDatabases"), type: "kb_database" as const },
              { title: t("build.refsKbCollections"), type: "kb_collection" as const },
              { title: t("build.refsKbDocuments"), type: "kb_document" as const },
              { title: t("build.refsArtifacts"), type: "build_artifact" as const },
            ].map((group) => {
              const items = candidateList.filter((ref) => ref.type === group.type);
              if (items.length === 0) return null;
              return (
                <div key={group.type}>
                  <h3 className="a-section-title mb-1.5">{group.title}</h3>
                  <ul className="divide-y divide-line-subtle rounded-[--radius-md] border border-line-subtle">
                    {items.map((ref) => {
                      const selected = selectedRefKeys.has(contextRefKey(ref));
                      return (
                        <li key={contextRefKey(ref)}>
                          <button
                            type="button"
                            className="flex w-full items-start gap-2 px-3 py-2 text-left text-[11px] hover:bg-surface-sunken disabled:opacity-60"
                            disabled={selected}
                            onClick={() => addContextRef(ref)}
                          >
                            <span className="min-w-0 flex-1">
                              <span className="block truncate text-ink">
                                {contextRefLabel(ref)}
                              </span>
                              {contextRefSecondary(ref) && (
                                <span className="mt-0.5 block truncate font-mono text-[10px] text-ink-subtle">
                                  {contextRefSecondary(ref)}
                                </span>
                              )}
                            </span>
                            {selected && (
                              <span className="shrink-0 text-[10px] text-success">
                                {t("build.refsSelected")}
                              </span>
                            )}
                          </button>
                        </li>
                      );
                    })}
                  </ul>
                </div>
              );
            })}
            {refCandidates.data && candidateList.length === 0 && (
              <p className="text-[11px] text-ink-subtle">{t("build.refsEmpty")}</p>
            )}
          </div>
        </div>
      </Modal>

      <Modal
        open={importArtifact !== null}
        onClose={() => {
          setImportArtifact(null);
          setImportConfirm(false);
        }}
        title={t("build.importKbTitle")}
        description={importArtifact?.path}
        width="max-w-lg"
        footer={
          <div className="flex justify-end gap-2">
            <button
              type="button"
              className="a-btn a-btn-outline !py-1 text-[11px]"
              onClick={() => {
                setImportArtifact(null);
                setImportConfirm(false);
              }}
            >
              {t("common.cancel")}
            </button>
            <button
              type="button"
              className="a-btn a-btn-primary !py-1 text-[11px]"
              disabled={
                !effectiveImportDb ||
                !effectiveImportCollection ||
                !importConfirm ||
                importArtifactMutation.isPending
              }
              onClick={() => {
                if (!importArtifact) return;
                importArtifactMutation.mutate({
                  artifactId: importArtifact.id,
                  databaseName: effectiveImportDb,
                  collectionName: effectiveImportCollection,
                });
              }}
            >
              {importArtifactMutation.isPending
                ? t("build.importing")
                : t("build.importKbSubmit")}
            </button>
          </div>
        }
      >
        <div className="space-y-3">
          <p className="text-[11px] text-ink-subtle">{t("build.importKbDesc")}</p>
          <label className="block text-[11px] text-ink-subtle">
            {t("build.importKbDatabase")}
            <select
              className="a-input mt-1"
              value={effectiveImportDb}
              onChange={(event) => {
                setImportDb(event.target.value);
                setImportCollection("");
              }}
            >
              {importDatabases.length === 0 && (
                <option value="">{t("build.importKbPick")}</option>
              )}
              {importDatabases.map((item) => (
                <option key={item.name} value={item.name}>
                  {item.name}
                </option>
              ))}
            </select>
          </label>
          <label className="block text-[11px] text-ink-subtle">
            {t("build.importKbCollection")}
            <select
              className="a-input mt-1"
              value={effectiveImportCollection}
              onChange={(event) => setImportCollection(event.target.value)}
            >
              {importCollections.length === 0 && (
                <option value="">{t("build.importKbPick")}</option>
              )}
              {importCollections.map((item) => (
                <option key={item.collection_name} value={item.collection_name}>
                  {item.collection_name}
                </option>
              ))}
            </select>
          </label>
          <label className="flex items-start gap-2 text-[11px] text-ink">
            <input
              type="checkbox"
              className="mt-0.5"
              checked={importConfirm}
              onChange={(event) => setImportConfirm(event.target.checked)}
            />
            <span>{t("build.importKbConfirmCheck")}</span>
          </label>
          {importArtifactMutation.isError && (
            <ErrorNotice message={(importArtifactMutation.error as Error).message} />
          )}
        </div>
      </Modal>
      <TaskCreateDialog
        open={!!taskCreate}
        projects={activeProjects}
        projectsLoading={workspaces.isLoading}
        projectsError={workspaces.isError ? (workspaces.error as Error).message : null}
        busy={createPaTask.isPending}
        createError={createPaTask.error ? (createPaTask.error as Error).message : null}
        initialGoal={taskCreate?.goal ?? ""}
        initialTitle={taskCreate?.title ?? ""}
        initialProjectId={activeWorkspace?.id ?? ""}
        onClose={() => {
          if (!createPaTask.isPending) setTaskCreate(null);
        }}
        onSubmit={(spec) => createPaTask.mutate(spec)}
      />
      {paPanelOpen && activeWorkspace && (
        <ProjectStatePanel
          workspaceId={activeWorkspace.id}
          onNewTask={(text) => {
            setPaPanelOpen(false);
            setTaskCreate({ goal: text, title: text.slice(0, 80) });
          }}
          onClose={() => setPaPanelOpen(false)}
        />
      )}
    </div>
  );
}
