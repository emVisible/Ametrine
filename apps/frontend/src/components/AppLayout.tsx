// src/components/AppLayout.tsx
import { useCallback, useDeferredValue, useEffect, useMemo, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { NavLink, Outlet, useLocation, useNavigate } from "react-router";
import brandIcon from "../assets/icon.png";
import useAuthStore from "../stores/useAuthStore";
import useSessionStore, { type Session } from "../stores/sessionStore";
import useStreamStore from "../stores/streamStore";
import { useCurrentUser } from "../hooks/useAuth";
import { useTheme } from "../hooks/useTheme";
import { useRovingTabs } from "../hooks/useRovingTabs";
import { useI18n } from "../i18n/context";
import { useConfirm } from "../hooks/useConfirm";
import { LangSwitcher } from "../i18n/I18nProvider";
import type { MsgKey } from "../i18n";
import { applyDocumentTitle, pageTitleForPath } from "../utils/pageTitles";
import { pageLoaders, preloadRoute } from "../pageLoaders";
import { buildAPI, type BuildSession } from "../api/build";
import { conversationAPI } from "../api/converstion";
import { isIslaUnifiedEntryEnabled } from "../utils/islaFeature";
import CommandPalette from "./CommandPalette";
import {
  ArchiveIcon,
  ChatIcon,
  ChevronDownIcon,
  ChevronRightIcon,
  CloseIcon,
  EditIcon,
  GaugeIcon,
  LayersIcon,
  LibraryIcon,
  LogoutIcon,
  MenuIcon,
  MoonIcon,
  PinIcon,
  PlusIcon,
  SearchIcon,
  SettingsIcon,
  ShieldIcon,
  SparkIcon,
  WarningIcon,
  SunIcon,
  UserIcon,
} from "./icons";

// 编译期由 vite 从 package.json 注入（见 vite.config.ts 的 define 与 src/version.d.ts）
const APP_VERSION = import.meta.env.VITE_APP_VERSION;
type Mode = "rag" | "build";
const MODE_ROUTE: Record<Mode, string> = { rag: "rag", build: "build" };

interface NavEntry {
  to: string;
  /** 存文案键而不是文案：切语言时不必重建这张表 */
  labelKey: MsgKey;
  Icon: typeof ChatIcon;
  adminOnly?: boolean;
  /** NavLink 默认对后代路径也判 active，叶子路由必须 end，否则 /admin 会在 /admin/xxx 上同时高亮 */
  exact?: boolean;
}

const NAV: NavEntry[] = [
  { to: "/dashboard", labelKey: "page.dashboard", Icon: GaugeIcon, exact: true },
  { to: "/admin/vector", labelKey: "page.vector", Icon: LibraryIcon },
  // 回答质量队列是管理员的日常入口：先看哪些回答不值得信，再回知识库修它
  { to: "/admin/queue", labelKey: "page.queue", Icon: WarningIcon, exact: true, adminOnly: true },
  // 模型推理排在知识库之后：它决定「答得好不好」的上限，但不是每天都进的地方
  {
    to: "/admin/inference",
    labelKey: "page.inference",
    Icon: LayersIcon,
    exact: true,
    adminOnly: true,
  },
  { to: "/admin/access", labelKey: "page.access", Icon: ShieldIcon, exact: true, adminOnly: true },
  { to: "/settings", labelKey: "page.settings", Icon: SettingsIcon, exact: true },
];

const BUCKETS = ["today", "yesterday", "week", "month", "earlier"] as const;
type Bucket = (typeof BUCKETS)[number];

function bucketOf(iso: string): Bucket {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "earlier";
  const today = new Date();
  const startOfToday = new Date(
    today.getFullYear(),
    today.getMonth(),
    today.getDate(),
  );
  const days = Math.floor(
    (+startOfToday -
      +new Date(d.getFullYear(), d.getMonth(), d.getDate())) /
      86_400_000,
  );
  if (days <= 0) return "today";
  if (days === 1) return "yesterday";
  if (days < 7) return "week";
  if (days < 30) return "month";
  return "earlier";
}

function ActiveBar({ show }: { show: boolean }) {
  if (!show) return null;
  return (
    <span
      aria-hidden
      className="absolute inset-y-1 left-0 w-[2px] rounded-r-full bg-accent"
    />
  );
}

function SessionRow({
  session,
  active,
  renaming,
  leaving,
  onOpen,
  onStartRename,
  onCommitRename,
  onCancelRename,
  onDelete,
}: {
  session: Session;
  active: boolean;
  renaming: boolean;
  leaving: boolean;
  onOpen: () => void;
  onStartRename: () => void;
  onCommitRename: (title: string) => void;
  onCancelRename: () => void;
  onDelete: () => void;
}) {
  const { t } = useI18n();
  const streaming = useStreamStore((s) => s.active[session.id] === true);

  // 进入重命名时自动全选：用回调 ref 在挂载那一刻处理，不需要 effect 同步 state
  const selectOnMount = (el: HTMLInputElement | null) => {
    if (el) el.select();
  };

  if (renaming) {
    return (
      <li className="px-2 py-0.5">
        {/* 输入框只在重命名期间挂载，用 defaultValue 取初值即可，
            不需要 effect 把 title 同步进 state */}
        <input
          ref={selectOnMount}
          defaultValue={session.title}
          onBlur={(e) =>
            onCommitRename(e.target.value.trim() || session.title)
          }
          onKeyDown={(e) => {
            const value = e.currentTarget.value.trim();
            if (e.key === "Enter") onCommitRename(value || session.title);
            if (e.key === "Escape") onCancelRename();
          }}
          autoFocus
          aria-label={t("nav.renameSession")}
          className="a-input !py-1 text-[11px]"
        />
      </li>
    );
  }

  const title = session.title || t("session.newTitle");
  return (
    <li
      className={`group relative overflow-hidden transition-[max-height,opacity,transform] duration-[var(--dur-base)] ease-[var(--ease-in-out)] ${
        leaving ? "max-h-0 -translate-x-1 opacity-0" : "max-h-16"
      } ${active ? "bg-accent-soft" : "hover:bg-surface-hover"}`}
      onDoubleClick={onStartRename}
    >
      <button
        type="button"
        onClick={onOpen}
        className="relative w-full cursor-default py-1.5 pl-10 pr-8 text-left"
      >
        <ActiveBar show={active} />
        <span
          className={`block truncate text-[--text-sm] ${
            active ? "font-medium text-accent-ink" : "text-ink"
          }`}
        >
          {title}
        </span>
        {/* 生成中的会话要能在大老远就被认出来：否则切走了就不知道它还在跑 */}
        {streaming ? (
          <span className="mt-0.5 flex items-center gap-1.5 text-[11px] text-accent-ink">
            <span className="relative flex h-1.5 w-1.5 shrink-0" aria-hidden>
              <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-accent opacity-70" />
              <span className="relative inline-flex h-1.5 w-1.5 rounded-full bg-accent" />
            </span>
            {t("chat.streaming")}
          </span>
        ) : (
          <span className="mt-0.5 block text-[11px] text-ink-subtle tnum">
            {t("nav.messageCount", { n: session.messages.length })}
          </span>
        )}
      </button>
      <button
        type="button"
        onClick={onDelete}
        aria-label={t("nav.deleteSession", { title })}
        title={t("common.del")}
        className="absolute right-1.5 top-1.5 rounded-[--radius-sm] p-1 text-ink-subtle opacity-0 transition-ui hover:bg-danger-soft hover:text-danger focus-visible:opacity-100 group-hover:opacity-100"
      >
        <CloseIcon className="h-3.5 w-3.5" />
      </button>
    </li>
  );
}

export function BuildSessionRow({
  session,
  active,
  onOpen,
  onDelete,
  deleting,
  renaming,
  onStartRename,
  onCancelRename,
  onRename,
  onTogglePin,
  onArchive,
}: {
  session: BuildSession;
  active: boolean;
  onOpen: () => void;
  onDelete: () => void;
  deleting: boolean;
  renaming: boolean;
  onStartRename: () => void;
  onCancelRename: () => void;
  onRename: (title: string) => void;
  onTogglePin: () => void;
  onArchive: () => void;
}) {
  const { t } = useI18n();
  const title = session.title || session.id.slice(0, 8);
  const selectOnMount = (el: HTMLInputElement | null) => {
    if (el) el.select();
  };
  if (renaming) {
    return (
      <li className="px-2 py-0.5">
        <input
          ref={selectOnMount}
          defaultValue={title}
          onBlur={(event) => onRename(event.target.value.trim() || title)}
          onKeyDown={(event) => {
            const value = event.currentTarget.value.trim();
            if (event.key === "Enter") onRename(value || title);
            if (event.key === "Escape") onCancelRename();
          }}
          autoFocus
          aria-label={t("nav.renameSession")}
          className="a-input !py-1 text-[11px]"
        />
      </li>
    );
  }
  const dot =
    session.status === "running"
      ? "bg-accent animate-pulse"
      : session.status === "waiting"
        ? "bg-warning"
        : session.status === "failed" || session.status === "interrupted"
          ? "bg-danger"
          : "bg-line-strong";
  const preview = session.last_message || session.last_prompt || "—";
  const actionClass =
    "rounded-[--radius-sm] p-1 text-ink-subtle transition-ui hover:bg-surface-hover hover:text-ink focus-visible:opacity-100 disabled:opacity-50";
  return (
    <li className="group relative" data-leaving="false">
      <button
        type="button"
        onClick={onOpen}
        className={`w-full rounded-[--radius-md] px-2 py-1.5 pr-[5.5rem] text-left transition-ui ${
          active ? "bg-accent-soft" : "hover:bg-surface-hover"
        }`}
      >
        <span className="flex items-center gap-1.5">
          <span className={`h-1.5 w-1.5 shrink-0 rounded-full ${dot}`} aria-hidden />
          <span className={`min-w-0 flex-1 truncate text-[12px] ${active ? "font-medium text-accent-ink" : "text-ink"}`}>
            {title}
          </span>
          {session.pinned && (
            <PinIcon className="h-3 w-3 shrink-0 text-accent-ink" aria-label={t("nav.pinnedBuild")} />
          )}
          {session.kind === "creator" && (
            <span className="shrink-0 text-[10px] text-ink-subtle">{t("build.creator")}</span>
          )}
        </span>
        <span className="mt-0.5 block truncate pl-3 text-[10px] text-ink-subtle">{preview}</span>
      </button>
      <span className="absolute right-1 top-1 flex items-center gap-0.5 opacity-0 transition-ui focus-within:opacity-100 group-hover:opacity-100">
        <button
          type="button"
          onClick={(event) => {
            event.stopPropagation();
            onStartRename();
          }}
          aria-label={t("nav.renameSession")}
          title={t("nav.renameSession")}
          className={actionClass}
        >
          <EditIcon className="h-3 w-3" />
        </button>
        <button
          type="button"
          onClick={(event) => {
            event.stopPropagation();
            onTogglePin();
          }}
          aria-label={session.pinned ? t("nav.unpinBuild") : t("nav.pinBuild")}
          title={session.pinned ? t("nav.unpinBuild") : t("nav.pinBuild")}
          className={actionClass}
        >
          <PinIcon className="h-3 w-3" />
        </button>
        <button
          type="button"
          disabled={deleting}
          onClick={(event) => {
            event.stopPropagation();
            onArchive();
          }}
          aria-label={session.archived ? t("nav.unarchiveBuild") : t("nav.archiveBuild")}
          title={session.archived ? t("nav.unarchiveBuild") : t("nav.archiveBuild")}
          className={actionClass}
        >
          <ArchiveIcon className="h-3 w-3" />
        </button>
        <button
          type="button"
          disabled={deleting}
          onClick={(event) => {
            event.stopPropagation();
            onDelete();
          }}
          aria-label={t("nav.deleteSession", { title })}
          title={t("nav.deleteSession", { title })}
          className={`${actionClass} hover:bg-danger-soft hover:text-danger`}
        >
          <CloseIcon className="h-3 w-3" />
        </button>
      </span>
    </li>
  );
}

function ConversationZone({
  mode,
  onNavigate,
}: {
  mode: Mode;
  onNavigate?: () => void;
}) {
  const navigate = useNavigate();
  const { t } = useI18n();
  const sessions = useSessionStore((s) => s.sessions);
  const currentSessionId = useSessionStore((s) => s.currentSessionId);
  const createSession = useSessionStore((s) => s.createSession);
  const deleteSession = useSessionStore((s) => s.deleteSession);
  const renameSession = useSessionStore((s) => s.renameSession);
  const location = useLocation();
  const queryClient = useQueryClient();
  const [query, setQuery] = useState("");
  const deferredQuery = useDeferredValue(query);
  const [showArchived, setShowArchived] = useState(false);
  const [buildLimit, setBuildLimit] = useState(50);
  const [renamingBuildId, setRenamingBuildId] = useState<string | null>(null);
  const [renamingId, setRenamingId] = useState<string | null>(null);
  const [leavingIds, setLeavingIds] = useState<string[]>([]);

  const buildSessions = useQuery({
    queryKey: [
      "build",
      "sessions",
      { q: deferredQuery.trim(), archived: showArchived, limit: buildLimit },
    ],
    queryFn: () =>
      buildAPI.sessions({
        q: deferredQuery.trim() || undefined,
        archived: showArchived,
        limit: buildLimit,
      }),
    enabled: mode === "build",
    staleTime: 10_000,
  });
  const createBuild = useMutation({
    mutationFn: () => buildAPI.createSession("build"),
    onSuccess: (session) => {
      queryClient.invalidateQueries({ queryKey: ["build", "sessions"] });
      navigate(`/build/${session.id}`);
      onNavigate?.();
    },
  });
  const patchBuild = useMutation({
    mutationFn: ({
      id,
      body,
    }: {
      id: string;
      body: { title?: string; pinned?: boolean; archived?: boolean };
    }) => buildAPI.patchSession(id, body),
    onSuccess: (_data, variables) => {
      queryClient.invalidateQueries({ queryKey: ["build", "sessions"] });
      queryClient.invalidateQueries({ queryKey: ["build", "session", variables.id] });
      if (variables.body.archived === true && location.pathname === `/build/${variables.id}`) {
        navigate("/build");
      }
    },
  });
  const deleteBuild = useMutation({
    mutationFn: (id: string) => buildAPI.deleteSession(id),
    onSuccess: (_data, id) => {
      queryClient.invalidateQueries({ queryKey: ["build", "sessions"] });
      if (location.pathname === `/build/${id}`) navigate("/build");
    },
  });
  const confirm = useConfirm();

  // 只负责删；URL 与 store 的重新对齐交给 useSessionMessages 单点处理，
  // 这里再 navigate 会和它抢路由，把幽灵 convId 又写回去
  const commitDelete = useCallback(
    (ids: string[]) => {
      setLeavingIds((prev) => prev.filter((x) => !ids.includes(x)));
      ids.forEach((id) => deleteSession(id));
    },
    [deleteSession],
  );

  // 收起动画结束后才真正移除；计时器挂在 effect 上，卸载时自动清理
  useEffect(() => {
    if (leavingIds.length === 0) return;
    const timer = window.setTimeout(() => commitDelete(leavingIds), 190);
    return () => clearTimeout(timer);
  }, [leavingIds, commitDelete]);

  // 分组键用 bucket 标识符，文案留到渲染时再取：切语言不需要重算分组
  const groups = useMemo(() => {
    const needle = query.trim().toLowerCase();
    const list = sessions
      // 对话与检索已经合并：检索页签列出全部普通会话（含迁移前的 llm）。
      .filter(() => mode !== "build")
      .filter((s) => !needle || s.title.toLowerCase().includes(needle))
      .slice()
      .sort((a, b) => +new Date(b.updatedAt) - +new Date(a.updatedAt));

    const map = new Map<Bucket, Session[]>();
    for (const s of list) {
      const key = bucketOf(s.updatedAt);
      if (!map.has(key)) map.set(key, []);
      map.get(key)!.push(s);
    }
    return BUCKETS.filter((k) => map.has(k)).map((k) => ({
      bucket: k,
      items: map.get(k)!,
    }));
  }, [sessions, mode, query]);

  const buildItems = useMemo(
    () => buildSessions.data?.items ?? [],
    [buildSessions.data],
  );
  const buildGroups = useMemo(() => {
    const list = buildItems.slice();
    const map = new Map<Bucket, BuildSession[]>();
    for (const session of list) {
      const key = bucketOf(session.updated_at);
      if (!map.has(key)) map.set(key, []);
      map.get(key)!.push(session);
    }
    return BUCKETS.filter((key) => map.has(key)).map((key) => ({
      bucket: key,
      items: map.get(key)!,
    }));
  }, [buildItems]);

  const total =
    mode === "build"
      ? buildItems.length
      : groups.reduce((n, g) => n + g.items.length, 0);
  const buildHasMore = mode === "build" && Boolean(buildSessions.data?.has_more);
  const activeBuildId = /^\/build\/([^/]+)$/.exec(location.pathname)?.[1] ?? null;

  const open = (id: string) => {
    useSessionStore.getState().switchSession(id);
    navigate(`/${MODE_ROUTE[mode]}/${id}`);
    onNavigate?.();
  };

  const remove = (id: string) => {
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
      commitDelete([id]);
      return;
    }
    setLeavingIds((prev) => (prev.includes(id) ? prev : [...prev, id]));
  };

  const tabsRef = useRef<HTMLDivElement>(null);
  const switchMode = (m: Mode) => {
    if (m === mode) return;
    if (m === "build") {
      navigate("/build");
      onNavigate?.();
      return;
    }
    const first = sessions
      .slice()
      .sort((a, b) => +new Date(b.updatedAt) - +new Date(a.updatedAt))[0];
    if (first) {
      useSessionStore.getState().switchSession(first.id);
      navigate(`/rag/${first.id}`);
    } else {
      navigate("/rag");
    }
    onNavigate?.();
  };
  const onTabsKeyDown = useRovingTabs(tabsRef, {
    index: mode === "build" ? 1 : 0,
    onSelect: (i) => switchMode(i === 1 ? "build" : "rag"),
  });

  const newLabel = mode === "build" ? t("nav.newBuild") : t("nav.newRag");

  return (
    <section className="flex min-h-0 flex-1 flex-col pt-2">
      {/* 分隔线内缩而不是通栏：通栏那道线会被读成「另一块面板的顶边」，
          整条侧栏就变成两段硬拼在一起 */}
      <div className="mx-2 border-t border-line-subtle" />
      {/* 模式切换本身就是这一区的标题。以前上面另起一行写「对话」、下面 tab 又叫「对话」，
          同一个词两种含义贴在一起，而「新建」孤悬在右边 —— 现在 tab 与 + 同一行同一基线 */}
      <div className="flex items-center gap-1 px-2 py-2">
        <div
          ref={tabsRef}
          role="tablist"
          aria-label={t("nav.modeLabel")}
          onKeyDown={onTabsKeyDown}
          className="flex min-w-0 flex-1 rounded-[--radius-md] bg-surface-sunken p-0.5"
        >
          {(
            [
              ["rag", t("nav.modeRag"), SearchIcon],
              ["build", t("nav.modeBuild"), LayersIcon],
            ] as const
          ).map(([m, label, Icon]) => {
            const selected = mode === m;
            return (
              <button
                key={m}
                role="tab"
                aria-selected={selected}
                tabIndex={selected ? 0 : -1}
                type="button"
                onClick={() => switchMode(m)}
                title={label}
                className={`relative flex min-w-0 flex-1 items-center justify-center gap-1 whitespace-nowrap rounded-[--radius-sm] px-0.5 py-1.5 text-[11px] transition-ui ${
                  selected
                    ? "bg-surface font-medium text-ink shadow-card"
                    : "text-ink-subtle hover:text-ink-muted"
                }`}
              >
                <Icon className="h-3.5 w-3.5 shrink-0" />
                <span className="truncate">{label}</span>
              </button>
            );
          })}
        </div>
        <button
          type="button"
          disabled={mode === "build" && createBuild.isPending}
          onClick={() => {
            if (mode === "build") {
              createBuild.mutate();
              return;
            }
            createSession("rag").then((id) => {
              navigate(`/rag/${id}`, { replace: true });
              onNavigate?.();
            });
          }}
          aria-label={newLabel}
          title={newLabel}
          className="a-btn a-btn-ghost shrink-0 !px-1.5 !py-1"
        >
          <PlusIcon className="h-4 w-4" />
        </button>
      </div>

      <div className="px-2 pb-2">
        <div className="relative">
          <SearchIcon className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-ink-subtle" />
          <input
            value={query}
            onChange={(e) => {
              setQuery(e.target.value);
              setBuildLimit(50);
            }}
            placeholder={mode === "build" ? t("nav.searchBuildSessions") : t("nav.searchSessions")}
            aria-label={mode === "build" ? t("nav.searchBuildSessions") : t("nav.searchSessions")}
            className="a-input !py-1 pl-8 text-[11px]"
          />
        </div>
        {mode === "build" && (
          <button
            type="button"
            onClick={() => {
              setShowArchived((prev) => !prev);
              setBuildLimit(50);
            }}
            aria-pressed={showArchived}
            className={`mt-1.5 inline-flex items-center gap-1 rounded-[--radius-sm] px-1.5 py-0.5 text-[10px] transition-ui ${
              showArchived
                ? "bg-accent-soft text-accent-ink"
                : "text-ink-subtle hover:bg-surface-hover hover:text-ink-muted"
            }`}
          >
            <ArchiveIcon className="h-3 w-3" />
            {showArchived ? t("nav.showActiveBuilds") : t("nav.showArchivedBuilds")}
          </button>
        )}
      </div>

      <nav aria-label={t("nav.sessionHistory")} className="min-h-0 flex-1 overflow-y-auto pb-2">
        {total === 0 ? (
          <p className="px-3 py-4 text-center text-[11px] leading-relaxed text-ink-subtle">
            {query
              ? t("nav.noMatch")
              : mode === "build"
                ? showArchived
                  ? t("nav.noArchivedBuildSessions")
                  : t("nav.noBuildSessions")
                : t("nav.noSessions")}
          </p>
        ) : mode === "build" ? (
          <>
            {buildGroups.map((group) => (
              <div key={group.bucket} className="mb-0.5">
                <h3 className="a-section-title pb-1 pt-2 pl-10 pr-3 opacity-70">
                  {t(`nav.buckets.${group.bucket}`)}
                </h3>
                <ul className="anim-stagger">
                  {group.items.map((session) => (
                    <BuildSessionRow
                      key={session.id}
                      session={session}
                      active={activeBuildId === session.id}
                      deleting={deleteBuild.isPending || patchBuild.isPending}
                      renaming={renamingBuildId === session.id}
                      onStartRename={() => setRenamingBuildId(session.id)}
                      onCancelRename={() => setRenamingBuildId(null)}
                      onRename={(title) => {
                        setRenamingBuildId(null);
                        if (title !== session.title) {
                          patchBuild.mutate({ id: session.id, body: { title } });
                        }
                      }}
                      onTogglePin={() =>
                        patchBuild.mutate({
                          id: session.id,
                          body: { pinned: !session.pinned },
                        })
                      }
                      onArchive={() =>
                        patchBuild.mutate({
                          id: session.id,
                          body: { archived: !session.archived },
                        })
                      }
                      onOpen={() => {
                        navigate(`/build/${session.id}`);
                        onNavigate?.();
                      }}
                      onDelete={async () => {
                        const ok = await confirm({
                          title: t("nav.deleteSession", {
                            title: session.title || session.id.slice(0, 8),
                          }),
                          tone: "danger",
                        });
                        if (ok) deleteBuild.mutate(session.id);
                      }}
                    />
                  ))}
                </ul>
              </div>
            ))}
            {buildHasMore && (
              <div className="px-3 py-2">
                <button
                  type="button"
                  className="a-btn a-btn-ghost w-full !justify-center !py-1 text-[11px]"
                  disabled={buildSessions.isFetching}
                  onClick={() => setBuildLimit((limit) => limit + 50)}
                >
                  {buildSessions.isFetching ? t("common.loading") : t("nav.loadMoreSessions")}
                </button>
              </div>
            )}
          </>
        ) : (
          groups.map((g) => (
            <div key={g.bucket} className="mb-0.5">
              <h3 className="a-section-title pb-1 pt-2 pl-10 pr-3 opacity-70">
                {t(`nav.buckets.${g.bucket}`)}
              </h3>
              <ul className="anim-stagger">
                {g.items.map((s) => (
                  <SessionRow
                    key={s.id}
                    session={s}
                    active={currentSessionId === s.id}
                    renaming={renamingId === s.id}
                    leaving={leavingIds.includes(s.id)}
                    onOpen={() => open(s.id)}
                    onStartRename={() => setRenamingId(s.id)}
                    onCommitRename={(title) => {
                      renameSession(s.id, title);
                      setRenamingId(null);
                    }}
                    onCancelRename={() => setRenamingId(null)}
                    onDelete={() => remove(s.id)}
                  />
                ))}
              </ul>
            </div>
          ))
        )}
      </nav>
    </section>
  );
}

function UserMenu({ name, email }: { name: string; email: string }) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  const navigate = useNavigate();
  const { t } = useI18n();
  const logout = useAuthStore((s) => s.logout);

  useEffect(() => {
    if (!open) return;
    const onDoc = (e: MouseEvent) => {
      if (!ref.current?.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && setOpen(false);
    document.addEventListener("mousedown", onDoc);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDoc);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  const go = (path: string) => {
    setOpen(false);
    navigate(path);
  };

  return (
    <div ref={ref} className="relative min-w-0 flex-1">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        aria-haspopup="menu"
        className="flex w-full items-center gap-2.5 rounded-[--radius-md] px-2 py-1.5 text-left transition-ui hover:bg-surface-hover"
      >
        <span className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-accent-soft text-[11px] font-semibold text-accent-ink">
          {name?.charAt(0)?.toUpperCase() || "U"}
        </span>
        <span className="min-w-0 flex-1 truncate text-[--text-sm] text-ink">
          {name}
        </span>
        <ChevronDownIcon
          className={`h-3.5 w-3.5 shrink-0 text-ink-subtle transition-ui ${open ? "rotate-180" : ""}`}
        />
      </button>

      {open && (
        <div
          role="menu"
          className="a-card anim-pop absolute bottom-full left-0 z-20 mb-1.5 w-52 overflow-hidden py-1 shadow-pop"
        >
          <div className="border-b border-line-subtle px-3 py-2">
            <p className="truncate text-[--text-sm] font-medium text-ink">{name}</p>
            <p className="truncate text-[11px] text-ink-subtle">{email || t("nav.noEmail")}</p>
          </div>
          <button
            role="menuitem"
            onClick={() => go("/profile")}
            className="flex w-full items-center gap-2.5 px-3 py-1.5 text-left text-[--text-sm] text-ink-muted transition-ui hover:bg-surface-hover hover:text-ink"
          >
            <UserIcon className="h-4 w-4" />
            {t("nav.profile")}
          </button>
          <button
            role="menuitem"
            onClick={() => go("/settings")}
            className="flex w-full items-center gap-2.5 px-3 py-1.5 text-left text-[--text-sm] text-ink-muted transition-ui hover:bg-surface-hover hover:text-ink"
          >
            <SettingsIcon className="h-4 w-4" />
            {t("page.settings")}
          </button>
          <div className="my-1 border-t border-line-subtle" />
          <button
            role="menuitem"
            onClick={() => {
              logout();
              navigate("/login");
            }}
            className="flex w-full items-center gap-2.5 px-3 py-1.5 text-left text-[--text-sm] text-danger transition-ui hover:bg-danger-soft"
          >
            <LogoutIcon className="h-4 w-4" />
            {t("nav.logout")}
          </button>
        </div>
      )}
    </div>
  );
}

function IslaSidebarZone({ onNavigate }: { onNavigate?: () => void }) {
  const { t } = useI18n();
  const location = useLocation();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const confirm = useConfirm();
  const [query, setQuery] = useState("");
  const [renamingBuildId, setRenamingBuildId] = useState<string | null>(null);
  const [legacyOpen, setLegacyOpen] = useState(() => /^\/rag\/[^/]+$/.test(location.pathname));

  const search = new URLSearchParams(location.search);
  const threadParam = search.get("thread");

  const conversationsQuery = useQuery({
    queryKey: ["isla", "threads"],
    queryFn: () => conversationAPI.list(),
    staleTime: 10_000,
  });
  const buildSessions = useQuery({
    queryKey: ["build", "sessions", { q: "", archived: false, limit: 50 }],
    queryFn: () => buildAPI.sessions({ limit: 50, archived: false }),
    staleTime: 10_000,
    refetchInterval: 10_000,
  });
  const createBuild = useMutation({
    mutationFn: () => buildAPI.createSession("build"),
    onSuccess: (session) => {
      queryClient.invalidateQueries({ queryKey: ["build", "sessions"] });
      navigate(`/build/${session.id}`);
      onNavigate?.();
    },
  });
  const patchBuild = useMutation({
    mutationFn: ({
      id,
      body,
    }: {
      id: string;
      body: { title?: string; pinned?: boolean; archived?: boolean };
    }) => buildAPI.patchSession(id, body),
    onSuccess: (_data, variables) => {
      queryClient.invalidateQueries({ queryKey: ["build", "sessions"] });
      queryClient.invalidateQueries({ queryKey: ["build", "session", variables.id] });
      if (variables.body.archived === true && location.pathname === `/build/${variables.id}`) {
        navigate("/build");
      }
    },
  });
  const deleteBuild = useMutation({
    mutationFn: (id: string) => buildAPI.deleteSession(id),
    onSuccess: (_data, id) => {
      queryClient.invalidateQueries({ queryKey: ["build", "sessions"] });
      if (location.pathname === `/build/${id}`) navigate("/build");
    },
  });

  const conversations = useMemo(() => conversationsQuery.data ?? [], [conversationsQuery.data]);
  const islaThreads = useMemo(
    () => conversations.filter((item) => item.mode === "isla"),
    [conversations],
  );
  const needle = query.trim().toLowerCase();
  const filteredConversations = useMemo(
    () =>
      conversations.filter(
        (item) =>
          !needle ||
          (item.title || "").toLowerCase().includes(needle) ||
          (item.last_message || "").toLowerCase().includes(needle),
      ),
    [conversations, needle],
  );
  const islaConversations = useMemo(
    () => filteredConversations.filter((item) => item.mode === "isla"),
    [filteredConversations],
  );
  const legacyConversations = useMemo(
    () => filteredConversations.filter((item) => item.mode !== "isla"),
    [filteredConversations],
  );
  const openConversation = (conv: (typeof conversations)[number]) => {
    if (conv.mode === "isla") {
      navigate(`/isla?thread=${encodeURIComponent(conv.id)}`);
      onNavigate?.();
      return;
    }
    // 旧检索会话还带着 sessionStore 的本地壳：新设备/清缓存后直接打开 /rag/:id
    // 会被 useSessionMessages 当幽灵 ID 弹回 /rag；先用服务端这条记录补一个空壳，
    // 页面随后从服务端回灌消息，旧记录在统一入口里仍可只读打开。
    useSessionStore.setState((state) => {
      if (state.sessions.some((item) => item.id === conv.id && item.mode === "rag")) {
        return state;
      }
      const sessions = state.sessions.filter((item) => item.id !== conv.id);
      sessions.push({
        id: conv.id,
        title: conv.title || "",
        mode: "rag",
        messages: [],
        createdAt: conv.created_at,
        updatedAt: conv.updated_at,
      });
      return { sessions };
    });
    navigate(`/rag/${conv.id}`);
    onNavigate?.();
  };
  const buildItems = useMemo(
    () =>
      (buildSessions.data?.items ?? []).filter(
        (item) =>
          !needle ||
          (item.title || "").toLowerCase().includes(needle) ||
          (item.last_message || "").toLowerCase().includes(needle) ||
          (item.last_prompt || "").toLowerCase().includes(needle),
      ),
    [buildSessions.data, needle],
  );
  const activeBuildId = /^\/build\/([^/]+)$/.exec(location.pathname)?.[1] ?? null;
  const activeRagId = /^\/rag\/([^/]+)$/.exec(location.pathname)?.[1] ?? null;
  const onIslaFlow = location.pathname === "/isla" && !search.get("tab");
  const activeIslaThreadId = onIslaFlow
    ? threadParam === "new"
      ? null
      : threadParam ?? islaThreads[0]?.id ?? null
    : null;

  return (
    <section className="flex min-h-0 flex-1 flex-col pt-2">
      <div className="mx-2 border-t border-line-subtle" />
      <div className="flex items-center gap-1 px-2 pb-1.5 pt-2">
        <h2 className="min-w-0 flex-1 truncate text-[11px] font-semibold tracking-wide text-ink-subtle">
          {t("isla.thread.title")}
        </h2>
        <button
          type="button"
          onClick={() => {
            navigate("/isla?thread=new");
            onNavigate?.();
          }}
          className="a-btn a-btn-ghost !px-1.5 !py-1"
          aria-label={t("isla.thread.new")}
          title={t("isla.thread.new")}
        >
          <PlusIcon className="h-3.5 w-3.5" />
        </button>
      </div>
      <div className="px-2 pb-2">
        <div className="relative">
          <SearchIcon className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-ink-subtle" />
          <input
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder={t("nav.searchSessions")}
            aria-label={t("nav.searchSessions")}
            className="a-input !py-1 pl-8 text-[11px]"
          />
        </div>
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain px-2 pb-2">
        {conversationsQuery.isLoading && conversations.length === 0 ? (
          <p className="px-2 py-1 text-[11px] text-ink-subtle">{t("common.loading")}</p>
        ) : filteredConversations.length === 0 ? (
          <p className="rounded-[--radius-md] border border-line-subtle bg-surface-sunken/50 px-2.5 py-2 text-[11px] text-ink-subtle">
            {query ? t("nav.noMatch") : t("isla.thread.emptyTitle")}
          </p>
        ) : (
          <>
            {islaConversations.length === 0 ? (
              <p className="px-2 py-1 text-[11px] text-ink-subtle">{t("isla.thread.emptyTitle")}</p>
            ) : (
              <ul className="space-y-0.5">
                {islaConversations.map((conv) => {
                  const active = activeIslaThreadId === conv.id;
                  return (
                    <li key={conv.id}>
                      <button
                        type="button"
                        onClick={() => openConversation(conv)}
                        title={conv.title || t("isla.thread.title")}
                        className={`flex w-full items-center gap-2 rounded-[--radius-md] px-2 py-1.5 text-left text-[12px] transition-ui ${
                          active
                            ? "bg-accent-soft font-medium text-accent-ink"
                            : "text-ink-muted hover:bg-surface-hover hover:text-ink"
                        }`}
                      >
                        <span
                          aria-hidden
                          className={`h-1.5 w-1.5 shrink-0 rounded-full ${
                            active ? "bg-accent" : "bg-ink-subtle/40"
                          }`}
                        />
                        <span className="min-w-0 flex-1 truncate">
                          {conv.title || t("isla.thread.new")}
                        </span>
                      </button>
                    </li>
                  );
                })}
              </ul>
            )}
            {legacyConversations.length > 0 && (
              <details
                open={legacyOpen || needle.length > 0}
                onToggle={(event) => setLegacyOpen(event.currentTarget.open)}
                className="mt-1.5"
              >
                <summary className="flex cursor-pointer select-none items-center gap-1 rounded-[--radius-sm] px-2 py-1 text-[10px] font-medium text-ink-subtle transition-ui hover:bg-surface-hover hover:text-ink-muted">
                  {t("isla.sidebar.legacySection", { n: legacyConversations.length })}
                </summary>
                <ul className="mt-0.5 space-y-0.5 border-l border-line-subtle pl-1.5">
                  {legacyConversations.map((conv) => {
                    const active = activeRagId === conv.id;
                    return (
                      <li key={conv.id}>
                        <button
                          type="button"
                          onClick={() => openConversation(conv)}
                          title={conv.title || t("isla.thread.title")}
                          className={`flex w-full items-center gap-2 rounded-[--radius-md] px-2 py-1 text-left text-[11px] transition-ui ${
                            active
                              ? "bg-accent-soft font-medium text-accent-ink"
                              : "text-ink-subtle hover:bg-surface-hover hover:text-ink"
                          }`}
                        >
                          <span className="min-w-0 flex-1 truncate">
                            {conv.title || t("isla.thread.new")}
                          </span>
                        </button>
                      </li>
                    );
                  })}
                </ul>
              </details>
            )}
          </>
        )}

        <div className="mt-3.5 flex items-center gap-1 border-t border-line-subtle px-0.5 pb-1 pt-2.5">
          <h2 className="min-w-0 flex-1 truncate text-[11px] font-semibold tracking-wide text-ink-subtle">
            {t("nav.modeBuild")}
          </h2>
          <button
            type="button"
            disabled={createBuild.isPending}
            onClick={() => createBuild.mutate()}
            className="a-btn a-btn-ghost !px-1.5 !py-1"
            aria-label={t("nav.newBuild")}
            title={t("nav.newBuild")}
          >
            <PlusIcon className="h-3.5 w-3.5" />
          </button>
        </div>
        {buildSessions.isLoading && buildItems.length === 0 ? (
          <p className="px-2 py-1 text-[11px] text-ink-subtle">{t("common.loading")}</p>
        ) : buildItems.length === 0 ? (
          <p className="px-2 py-1 text-[11px] text-ink-subtle">
            {query ? t("nav.noMatch") : t("nav.noBuildSessions")}
          </p>
        ) : (
          <ul className="anim-stagger space-y-0.5">
            {buildItems.map((session) => (
              <BuildSessionRow
                key={session.id}
                session={session}
                active={activeBuildId === session.id}
                deleting={deleteBuild.isPending || patchBuild.isPending}
                renaming={renamingBuildId === session.id}
                onStartRename={() => setRenamingBuildId(session.id)}
                onCancelRename={() => setRenamingBuildId(null)}
                onRename={(title) => {
                  setRenamingBuildId(null);
                  if (title !== session.title) {
                    patchBuild.mutate({ id: session.id, body: { title } });
                  }
                }}
                onTogglePin={() =>
                  patchBuild.mutate({
                    id: session.id,
                    body: { pinned: !session.pinned },
                  })
                }
                onArchive={() =>
                  patchBuild.mutate({
                    id: session.id,
                    body: { archived: !session.archived },
                  })
                }
                onOpen={() => {
                  navigate(`/build/${session.id}`);
                  onNavigate?.();
                }}
                onDelete={async () => {
                  const ok = await confirm({
                    title: t("nav.deleteSession", {
                      title: session.title || session.id.slice(0, 8),
                    }),
                    tone: "danger",
                  });
                  if (ok) deleteBuild.mutate(session.id);
                }}
              />
            ))}
          </ul>
        )}
      </div>
    </section>
  );
}

function SidebarBody({
  isAdmin,
  isPersonal,
  unifiedPersonal,
  mode,
  userName,
  userEmail,
  onNavigate,
  onOpenPalette,
}: {
  isAdmin: boolean;
  isPersonal: boolean;
  unifiedPersonal: boolean;
  mode: Mode;
  userName: string;
  userEmail: string;
  onNavigate?: () => void;
  onOpenPalette?: () => void;
}) {
  const { t } = useI18n();
  return (
    <>
      <div className="flex h-12 shrink-0 items-center gap-2 border-b border-line-subtle px-3.5">
        <img src={brandIcon} alt="" className="h-5 w-5" />
        <span className="flex-1 text-[--text-base] font-semibold tracking-[-0.015em] text-ink">
          {t("app.name")}
        </span>
        {onOpenPalette && (
          <button
            type="button"
            onClick={onOpenPalette}
            aria-label={t("nav.searchJump")}
            title={t("nav.searchJumpKeys")}
            className="a-btn a-btn-ghost !px-1.5 !py-1"
          >
            <SearchIcon className="h-3.5 w-3.5" />
            <kbd className="text-[10px] text-ink-subtle">K</kbd>
          </button>
        )}
        <span className="text-[10px] text-ink-subtle tnum">v{APP_VERSION}</span>
      </div>

      <nav aria-label={t("nav.main")} className="shrink-0 space-y-px px-2 py-2">
        {NAV.filter((e) => !e.adminOnly || isAdmin).map(({ to, labelKey, Icon, exact }) => (
          <NavLink
            key={to}
            to={to}
            end={exact}
            onClick={onNavigate}
            className={({ isActive }) =>
              `relative flex items-center gap-2 rounded-[--radius-md] px-2 py-1.5 text-[--text-sm] transition-ui ${
                isActive
                  ? "bg-accent-soft font-medium text-accent-ink"
                  : "text-ink-muted hover:bg-surface-hover hover:text-ink"
              }`
            }
          >
            {({ isActive }) => (
              <>
                <ActiveBar show={isActive} />
                <Icon className="h-4 w-4 shrink-0" />
                <span className="truncate">{t(labelKey)}</span>
              </>
            )}
          </NavLink>
        ))}
      </nav>

      {isPersonal && (
        <div className="px-2 pb-2">
          <NavLink
            to="/isla"
            onClick={onNavigate}
            className={({ isActive }) =>
              `group flex items-center gap-2.5 rounded-[--radius-lg] border px-2.5 py-2.5 transition-ui ${
                isActive
                  ? "border-accent-border bg-accent-soft text-accent-ink shadow-card"
                  : "border-line bg-surface text-ink hover:border-line-strong hover:bg-surface-hover"
              }`
            }
          >
            {({ isActive }) => (
              <>
                <span
                  className={`flex h-8 w-8 shrink-0 items-center justify-center rounded-full ${
                    isActive
                      ? "bg-accent text-ink-inverse"
                      : "bg-accent-soft text-accent-ink"
                  }`}
                >
                  <SparkIcon className="h-4 w-4" />
                </span>
                <span className="min-w-0 flex-1">
                  <span className="block text-[--text-sm] font-semibold leading-tight">
                    {t("page.isla")}
                  </span>
                  <span
                    className={`mt-0.5 block truncate text-[10px] ${
                      isActive ? "text-accent-ink/80" : "text-ink-subtle"
                    }`}
                  >
                    {t("nav.islaBlurb")}
                  </span>
                </span>
                <ChevronRightIcon className="h-3.5 w-3.5 shrink-0 opacity-60" />
              </>
            )}
          </NavLink>
        </div>
      )}

      {unifiedPersonal ? (
        <IslaSidebarZone onNavigate={onNavigate} />
      ) : (
        <ConversationZone mode={mode} onNavigate={onNavigate} />
      )}

      <div className="flex shrink-0 items-center gap-1 border-t border-line-subtle p-2">
        <UserMenu name={userName} email={userEmail} />
        {/* 语言切换在登录页之外也必须有：登录后才是日常使用的界面 */}
        <LangSwitcher compact />
        <ThemeButton />
      </div>
    </>
  );
}

function ThemeButton() {
  const { theme, toggle } = useTheme();
  const { t } = useI18n();
  const dark = theme === "dark";
  return (
    <button
      type="button"
      onClick={toggle}
      aria-label={t(dark ? "theme.switchToLight" : "theme.switchToDark")}
      title={t(dark ? "theme.toLight" : "theme.toDark")}
      className="a-btn a-btn-ghost shrink-0 !px-1.5"
    >
      {dark ? <SunIcon className="h-4 w-4" /> : <MoonIcon className="h-4 w-4" />}
    </button>
  );
}

export default function AppLayout() {
  const { data: user } = useCurrentUser();
  const { toggle } = useTheme();
  const { t } = useI18n();
  const location = useLocation();
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [paletteOpen, setPaletteOpen] = useState(false);
  const mainRef = useRef<HTMLElement>(null);

  const activeMode: Mode = location.pathname.startsWith("/build") ? "build" : "rag";
  const routeRoot = `/${location.pathname.split("/")[1] ?? ""}`;
  const isAdmin = !!user?.permissions?.includes("admin");
  const isPersonal = user?.tenant_mode === "personal";
  const unifiedPersonal = isPersonal && isIslaUnifiedEntryEnabled();
  const userName = user?.name ?? t("nav.signedOut");
  const userEmail = user?.email ?? "";

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setPaletteOpen((v) => !v);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  // t 随语言变化，所以切语言时标题立刻跟上（不等下一次跳转）
  useEffect(() => {
    const key = pageTitleForPath(location.pathname);
    applyDocumentTitle(key ? t(key) : null);
  }, [location.pathname, t]);

  // 首帧之后把所有路由分片预取一遍：动态 import 按 specifier 缓存，
  // 取过一次的页面再跳转就是同步命中，不会再出现「内容区空一帧」。
  // 用 import() 而不是写死的 <link rel=modulepreload>，分片哈希变了也不用重新构建 HTML。
  useEffect(() => {
    const run = () => {
      for (const load of pageLoaders) preloadRoute(load).catch(() => {});
    };
    if (typeof window.requestIdleCallback === "function") {
      const id = window.requestIdleCallback(run, { timeout: 2500 });
      return () => window.cancelIdleCallback(id);
    }
    const timer = window.setTimeout(run, 1200);
    return () => clearTimeout(timer);
  }, []);

  // 换页回到顶部。以前是靠 <main key=...> 重建节点顺带做到的，
  // 但重建会让整块正文从 opacity:0 重新入场 —— 那就是跳转时的白屏。
  useEffect(() => {
    mainRef.current?.scrollTo(0, 0);
  }, [location.pathname]);

  return (
    <div id="app-shell" className="flex h-screen overflow-hidden bg-canvas">
      {/* 键盘用户不必穿过整条侧栏（导航 + 全部会话行）才能碰到正文 */}
      <a
        href="#main-content"
        className="sr-only focus:not-sr-only focus:fixed focus:left-3 focus:top-3 focus:z-50 focus:rounded-[--radius-md] focus:bg-surface focus:px-3 focus:py-2 focus:text-[--text-sm] focus:font-medium focus:text-ink focus:shadow-pop"
      >
        {t("app.skipToMain")}
      </a>

      <aside className="hidden w-60 shrink-0 flex-col border-r border-line bg-surface md:flex">
        <SidebarBody
          isAdmin={isAdmin}
          isPersonal={isPersonal}
          unifiedPersonal={unifiedPersonal}
          mode={activeMode}
          userName={userName}
          userEmail={userEmail}
          onOpenPalette={() => setPaletteOpen(true)}
        />
      </aside>

      {drawerOpen && (
        <>
          <div
            className="anim-fade fixed inset-0 z-30 bg-[var(--overlay)] md:hidden"
            onClick={() => setDrawerOpen(false)}
          />
          <aside className="fixed inset-y-0 left-0 z-40 flex w-64 shrink-0 flex-col border-r border-line bg-surface shadow-modal md:hidden">
            <SidebarBody
              isAdmin={isAdmin}
              isPersonal={isPersonal}
              unifiedPersonal={unifiedPersonal}
              mode={activeMode}
              userName={userName}
              userEmail={userEmail}
              onNavigate={() => setDrawerOpen(false)}
            />
          </aside>
        </>
      )}

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex h-11 shrink-0 items-center gap-2 border-b border-line bg-surface px-3 md:hidden">
          <button
            type="button"
            onClick={() => setDrawerOpen(true)}
            aria-label={t("nav.openNav")}
            className="a-btn a-btn-ghost !px-1.5"
          >
            <MenuIcon className="h-5 w-5" />
          </button>
          <img src={brandIcon} alt="" className="h-4 w-4" />
          <span className="flex-1 text-[--text-sm] font-semibold text-ink">{t("app.name")}</span>
          <button
            type="button"
            onClick={() => setPaletteOpen(true)}
            aria-label={t("nav.searchJump")}
            className="a-btn a-btn-ghost !px-1.5"
          >
            <SearchIcon className="h-3.5 w-3.5" />
          </button>
          <LangSwitcher compact />
          <ThemeButton />
        </header>

        <main
          ref={mainRef}
          id="main-content"
          tabIndex={-1}
          className="min-h-0 flex-1 overflow-y-auto bg-canvas outline-none"
        >
          {/* 动画挂在内容上而不是滚动容器上：容器节点保持稳定，换页时正文
              从 35% 不透明度起步，最差也是「略淡的上一页」而不是空白一片。
              分段用路由根（/chat、/rag、/admin…）而不是完整 pathname：
              首次发送会把 /chat 改写成 /chat/<新会话 id>，那是同一个页面，
              不能在这里重建 —— 重建会连正在流式输出的消息一起丢掉。 */}
          <div key={routeRoot} className="anim-route h-full">
            <Outlet />
          </div>
        </main>
      </div>

      {paletteOpen && (
        <CommandPalette
          onClose={() => setPaletteOpen(false)}
          isAdmin={isAdmin}
          onToggleTheme={toggle}
        />
      )}
    </div>
  );
}
