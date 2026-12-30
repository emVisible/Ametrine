// src/components/AppLayout.tsx
import { useEffect, useMemo, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { NavLink, Outlet, useLocation, useNavigate } from "react-router";
import brandIcon from "../assets/icon.png";
import useAuthStore from "../stores/useAuthStore";
import { useCurrentUser, useMyTenants, useSwitchTenant } from "../hooks/useAuth";
import { useTheme } from "../hooks/useTheme";
import { useI18n } from "../i18n/context";
import { useConfirm } from "../hooks/useConfirm";
import { LangSwitcher } from "../i18n/I18nProvider";
import { applyDocumentTitle, pageTitleForPath } from "../utils/pageTitles";
import { pageLoaders, preloadRoute } from "../pageLoaders";
import { WorkspaceProvider } from "../workspace/WorkspaceContext";
import { APP_BAR } from "./layout";
import { buildAPI, type BuildSession } from "../api/build";
import { systemAPI } from "../api/system";
import { isBuildMismatch } from "../utils/buildMismatch";
import CommandPalette from "./CommandPalette";
import { CompanionAvatar } from "./amy/CompanionAvatar";
import { visibleSidebarGroups, type NavGroup } from "./sidebarNav";
import {
  ArchiveIcon,
  ChevronDownIcon,
  ChevronRightIcon,
  CheckIcon,
  CloseIcon,
  EditIcon,
  LogoutIcon,
  MenuIcon,
  MoonIcon,
  PinIcon,
  PlusIcon,
  SearchIcon,
  SettingsIcon,
  SunIcon,
  UserIcon,
} from "./icons";

// 编译期由 vite 从 package.json 注入（见 vite.config.ts 的 define 与 src/version.d.ts）
const APP_VERSION = import.meta.env.VITE_APP_VERSION;

function ActiveBar({ show }: { show: boolean }) {
  if (!show) return null;
  return (
    <span
      aria-hidden
      className="absolute inset-y-1 left-0 w-[2px] rounded-r-full bg-accent"
    />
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

function UserMenu({ name, email }: { name: string; email: string }) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  const navigate = useNavigate();
  const { t } = useI18n();
  const logout = useAuthStore((s) => s.logout);
  const { data: currentUser } = useCurrentUser();
  const { data: tenants } = useMyTenants(open);
  const switchTenant = useSwitchTenant();
  const activeTenantId = currentUser?.active_tenant_id ?? currentUser?.tenant_id ?? null;
  const onlyTenant = tenants?.length === 1 ? tenants[0] : null;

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
          className="a-card anim-pop absolute bottom-full left-0 z-20 mb-1.5 w-60 overflow-hidden py-1 shadow-pop"
        >
          <div className="border-b border-line-subtle px-3 py-2">
            <p className="truncate text-[--text-sm] font-medium text-ink">{name}</p>
            <p className="truncate text-[11px] text-ink-subtle">{email || t("nav.noEmail")}</p>
          </div>
          {tenants && tenants.length > 0 && (
            <div className="border-b border-line-subtle px-2 py-1.5">
              <p className="px-1 pb-1 text-[10px] font-medium text-ink-subtle">
                {t("nav.tenant")}
              </p>
              {onlyTenant ? (
                <p className="flex items-center gap-1.5 px-1 py-1 text-[12px] text-ink-muted">
                  <span className="min-w-0 flex-1 truncate">{onlyTenant.name}</span>
                  <span className="shrink-0 text-[10px] text-ink-subtle">
                    {t(onlyTenant.mode === "personal" ? "nav.personalTenant" : "nav.teamTenant")}
                  </span>
                </p>
              ) : (
                <div className="space-y-0.5">
                  {tenants.map((tenant) => {
                    const active = tenant.id === activeTenantId;
                    return (
                      <button
                        key={tenant.id}
                        type="button"
                        role="menuitemradio"
                        aria-checked={active}
                        disabled={active || switchTenant.isPending}
                        onClick={() =>
                          switchTenant.mutate(tenant.id, {
                            onSuccess: () => setOpen(false),
                          })
                        }
                        className={`flex w-full items-center gap-2 rounded-[--radius-sm] px-2 py-1 text-left text-[12px] transition-ui ${
                          active
                            ? "bg-accent-soft text-accent-ink"
                            : "text-ink-muted hover:bg-surface-hover hover:text-ink"
                        }`}
                      >
                        <span className="min-w-0 flex-1 truncate">{tenant.name}</span>
                        <span className="shrink-0 text-[10px] text-ink-subtle">
                          {t(tenant.mode === "personal" ? "nav.personalTenant" : "nav.teamTenant")}
                        </span>
                        {active && <CheckIcon className="h-3 w-3 shrink-0" />}
                      </button>
                    );
                  })}
                </div>
              )}
            </div>
          )}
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

function AmySidebarZone({ onNavigate }: { onNavigate?: () => void }) {
  const { t } = useI18n();
  const location = useLocation();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const confirm = useConfirm();
  const [query, setQuery] = useState("");
  const [renamingBuildId, setRenamingBuildId] = useState<string | null>(null);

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

  const needle = query.trim().toLowerCase();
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

  return (
    <section className="flex min-h-0 flex-1 flex-col pt-2">
      <div className="mx-2 border-t border-line-subtle" />
      <div className="flex items-center gap-1 px-2 pb-1.5 pt-2">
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
      <div className="px-2 pb-2">
        <div className="relative">
          <SearchIcon className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-ink-subtle" />
          <input
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder={t("nav.searchBuildSessions")}
            aria-label={t("nav.searchBuildSessions")}
            className="a-input !py-1 pl-8 text-[11px]"
          />
        </div>
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain px-2 pb-2">
        {buildSessions.isLoading && buildItems.length === 0 ? (
          <p className="px-2 py-1 text-[11px] text-ink-subtle">{t("common.loading")}</p>
        ) : buildSessions.isError ? (
          <p className="px-2 py-1 text-[11px] text-danger">
            {t("amy.loadFailed", { msg: (buildSessions.error as Error).message })}
          </p>
        ) : buildItems.length === 0 ? (
          <p className="px-2 py-1 text-[11px] leading-relaxed text-ink-subtle">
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

function SidebarNavGroup({
  group,
  onNavigate,
  className = "",
}: {
  group: NavGroup;
  onNavigate?: () => void;
  className?: string;
}) {
  const { t } = useI18n();
  return (
    <div className={`px-2 ${className}`}>
      <p className="px-2 pb-1 text-[10px] font-medium tracking-wide text-ink-subtle">
        {t(group.labelKey)}
      </p>
      <div className="space-y-px">
        {group.items.map(({ to, labelKey, Icon, exact }) => (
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
      </div>
    </div>
  );
}

function SidebarBody({
  isAdmin,
  isPersonal,
  userName,
  userEmail,
  onNavigate,
  onOpenPalette,
}: {
  isAdmin: boolean;
  isPersonal: boolean;
  userName: string;
  userEmail: string;
  onNavigate?: () => void;
  onOpenPalette?: () => void;
}) {
  const { t } = useI18n();
  return (
    <>
      <div className={`flex ${APP_BAR} shrink-0 items-center gap-2 border-b border-line-subtle px-3.5`}>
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

      <nav aria-label={t("nav.main")} className="flex min-h-0 flex-1 flex-col">
        {visibleSidebarGroups(isAdmin).filter((group) => group.key === "workspace").map((group) => (
          <SidebarNavGroup
            key={group.key}
            group={group}
            onNavigate={onNavigate}
            className="shrink-0 pb-1 pt-2"
          />
        ))}

        {isPersonal && (
          <div className="shrink-0 px-2 pb-2">
            <NavLink
              to="/amy"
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
                  <CompanionAvatar
                    companion={{ id: "amy", name: "Amy", color: "rose", is_default: true }}
                    size="lg"
                    ringClassName={isActive ? "ring-accent-border" : "ring-line-subtle"}
                  />
                  <span className="min-w-0 flex-1">
                    <span className="block text-[--text-sm] font-semibold leading-tight">
                      {t("page.amy")}
                    </span>
                    <span
                      className={`mt-0.5 block truncate text-[10px] ${
                        isActive ? "text-accent-ink/80" : "text-ink-subtle"
                      }`}
                    >
                      {t("nav.amyBlurb")}
                    </span>
                  </span>
                  <ChevronRightIcon className="h-3.5 w-3.5 shrink-0 opacity-60" />
                </>
              )}
            </NavLink>
          </div>
        )}

        {isPersonal && <AmySidebarZone onNavigate={onNavigate} />}

        {visibleSidebarGroups(isAdmin)
          .filter((group) => group.key === "management")
          .map((group) => (
            <SidebarNavGroup
              key={group.key}
              group={group}
              onNavigate={onNavigate}
              className="shrink-0 border-t border-line-subtle pb-1 pt-2"
            />
          ))}

        {visibleSidebarGroups(isAdmin)
          .filter((group) => group.key === "system")
          .map((group) => (
            <SidebarNavGroup
              key={group.key}
              group={group}
              onNavigate={onNavigate}
              className="shrink-0 border-t border-line-subtle pb-1 pt-2"
            />
          ))}
      </nav>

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
  const [buildMismatch, setBuildMismatch] = useState<{
    expected: string;
    actual: string;
  } | null>(null);
  const mainRef = useRef<HTMLElement>(null);

  const routeRoot = `/${location.pathname.split("/")[1] ?? ""}`;
  const isAdmin = !!user?.permissions?.includes("admin");
  const isPersonal = user?.tenant_mode === "personal";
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

  // 后端构建指纹与当前代码不一致时显式提示：开发时 Vite 热更了前端、旧后端进程
  // 仍在跑新接口会 404；收尾重启后轮询/聚焦会自动消掉提示，不靠刷新猜。
  useEffect(() => {
    let cancelled = false;
    const check = async () => {
      try {
        const info = await systemAPI.build();
        let expected = import.meta.env.VITE_BACKEND_BUILD ?? "";
        if (import.meta.env.DEV) {
          const response = await fetch("/__ametrine_build", { cache: "no-store" });
          if (response.ok) {
            const data = (await response.json()) as { fingerprint?: string };
            if (data?.fingerprint) expected = String(data.fingerprint);
          }
        }
        if (cancelled) return;
        setBuildMismatch(
          isBuildMismatch(expected, info.fingerprint)
            ? { expected: expected.trim(), actual: info.fingerprint }
            : null,
        );
      } catch {
        // 后端暂时不可达由现有错误态处理；这里不重复报错
      }
    };
    void check();
    const timer = window.setInterval(check, 15_000);
    window.addEventListener("focus", check);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
      window.removeEventListener("focus", check);
    };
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
              userName={userName}
              userEmail={userEmail}
              onNavigate={() => setDrawerOpen(false)}
              onOpenPalette={() => {
                setDrawerOpen(false);
                setPaletteOpen(true);
              }}
            />
          </aside>
        </>
      )}

      <div className="flex min-w-0 flex-1 flex-col">
        {buildMismatch && (
          <div
            role="status"
            className="flex flex-wrap items-center gap-x-2 border-b border-warning-border bg-warning-soft px-3 py-1.5 text-[11px] text-ink"
          >
            <span className="font-medium">
              {t("app.backendBuildMismatch", {
                expected: buildMismatch.expected,
                actual: buildMismatch.actual,
              })}
            </span>
          </div>
        )}
        <header className={`flex ${APP_BAR} shrink-0 items-center gap-2 border-b border-line bg-surface px-3 md:hidden`}>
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
              分段用路由根（/amy、/build、/admin…）而不是完整 pathname：
              首次发送会把 /amy 改写成 /amy?thread=…，那是同一个页面，
              不能在这里重建 —— 重建会连正在流式输出的消息一起丢掉。 */}
          <div key={routeRoot} className="anim-route h-full">
            <WorkspaceProvider>
              <Outlet />
            </WorkspaceProvider>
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
