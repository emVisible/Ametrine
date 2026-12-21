import type { ReactNode } from "react";
import { Link } from "react-router";
import { useQueryClient } from "@tanstack/react-query";
import { useConfirm } from "../hooks/useConfirm";
import { useI18n } from "../i18n/context";
import { LogoutIcon, RefreshIcon } from "../components/icons";
import { useMobileLogout, useMobileMe } from "./useMobileQueries";
import { useMobileAuthStore } from "../stores/useMobileAuthStore";

export function MobileShell({ children }: { children: ReactNode }) {
  const { t } = useI18n();
  const queryClient = useQueryClient();
  const confirm = useConfirm();
  const me = useMobileMe();
  const logout = useMobileLogout();
  const token = useMobileAuthStore((state) => state.token);
  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: ["mobile"] });
  };
  const askLogout = async () => {
    const ok = await confirm({
      title: t("mobile.logoutTitle"),
      message: t("mobile.logoutMessage"),
      confirmLabel: t("mobile.logout"),
      cancelLabel: t("common.cancel"),
      tone: "danger",
    });
    if (ok) logout.mutate();
  };
  return (
    <div
      className="min-h-[100dvh] bg-canvas text-ink"
      data-testid="mobile-shell"
    >
      <header
        className="sticky top-0 z-20 border-b border-line-subtle bg-surface/95 backdrop-blur"
        style={{ paddingTop: "env(safe-area-inset-top)" }}
      >
        <div className="mx-auto flex max-w-[42rem] items-center gap-2 px-3 py-2">
          <Link to="/m" className="flex min-h-[44px] min-w-0 items-center gap-2">
            <img
              src="/icons/icon-192.png"
              alt=""
              className="h-7 w-7 rounded-[--radius-sm]"
            />
            <span className="truncate text-[--text-sm] font-semibold text-ink">
              {t("mobile.inboxTitle")}
            </span>
          </Link>
          <span className="flex-1" />
          <button
            type="button"
            aria-label={t("mobile.refresh")}
            title={t("mobile.refresh")}
            className="inline-flex min-h-[44px] min-w-[44px] items-center justify-center rounded-[--radius-md] text-ink-subtle hover:bg-surface-hover hover:text-ink"
            onClick={refresh}
            disabled={!token}
          >
            <RefreshIcon className="h-4 w-4" aria-hidden />
          </button>
          <button
            type="button"
            aria-label={t("mobile.logout")}
            title={t("mobile.logout")}
            className="inline-flex min-h-[44px] min-w-[44px] items-center justify-center rounded-[--radius-md] text-ink-subtle hover:bg-surface-hover hover:text-danger"
            onClick={() => void askLogout()}
            disabled={logout.isPending}
          >
            <LogoutIcon className="h-4 w-4" aria-hidden />
          </button>
        </div>
        {me.data?.user && (
          <p className="mx-auto max-w-[42rem] px-3 pb-1.5 text-[10px] text-ink-subtle">
            {t("mobile.connectedAs", {
              name: me.data.user.name,
              device: me.data.device.name,
            })}
          </p>
        )}
        {logout.isError && (
          <p
            role="alert"
            className="mx-auto max-w-[42rem] px-3 pb-1.5 text-[10px] text-danger"
          >
            {t("mobile.logoutFailed", {
              msg: (logout.error as Error).message,
            })}
          </p>
        )}
      </header>
      <main
        className="mx-auto w-full max-w-[42rem] px-3 pt-3"
        style={{ paddingBottom: "max(2.5rem, env(safe-area-inset-bottom))" }}
      >
        {children}
      </main>
    </div>
  );
}
