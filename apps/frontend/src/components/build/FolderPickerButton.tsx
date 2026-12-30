import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { buildAPI } from "../../api/build";
import { useI18n } from "../../i18n/context";
import { shouldFallbackToFolderBrowser } from "../../utils/folderPicker";
import { ErrorNotice } from "../chat";
import { Modal } from "../ui";
import { ChevronRightIcon, FolderIcon } from "../icons";

/**
 * 文件夹选择：优先调用宿主原生选择器；无 GUI/远端返回不可用时自动回退到
 * 从允许根启动的服务端只读目录浏览器（无路径文本输入）。
 */
export function FolderBrowserBody({
  scope,
  onSelect,
}: {
  scope: "user" | "server";
  onSelect: (path: string) => void;
}) {
  const { t } = useI18n();
  const [path, setPath] = useState("");
  const query = useQuery({
    queryKey: ["build", "folder-browse", scope, path],
    queryFn: () => buildAPI.browseFolders(path, scope),
  });
  const data = query.data;
  return (
    <div className="space-y-3" data-testid="folder-browser">
      <p className="text-[11px] leading-relaxed text-ink-subtle">
        {t("folderPicker.browserDesc")}
      </p>
      <div className="flex flex-wrap items-center gap-2">
        <span className="inline-flex h-7 items-center gap-1.5 rounded-full border border-line-subtle bg-surface-sunken px-2.5 text-[11px] text-ink-muted">
          <FolderIcon className="h-3.5 w-3.5 shrink-0 text-accent" />
          <span className="max-w-[24rem] truncate font-mono text-[10px]" title={data?.path || t("folderPicker.roots")}>
            {data?.path || t("folderPicker.roots")}
          </span>
        </span>
        {data?.parent && (
          <button
            type="button"
            className="a-btn a-btn-outline !py-1 text-[11px]"
            onClick={() => setPath(data.parent || "")}
          >
            {t("folderPicker.parent")}
          </button>
        )}
        {!data?.path && data && data.roots.length > 0 && (
          <button
            type="button"
            className="a-btn a-btn-outline !py-1 text-[11px]"
            onClick={() => setPath(data.roots[0] || "")}
          >
            {t("folderPicker.enterRoot")}
          </button>
        )}
      </div>
      {query.isLoading && (
        <p className="text-[11px] text-ink-subtle">{t("common.loading")}</p>
      )}
      {query.isError && <ErrorNotice message={(query.error as Error).message} />}
      {data && data.entries.length === 0 && (
        <p className="text-[11px] text-ink-subtle">{t("folderPicker.empty")}</p>
      )}
      {data && data.entries.length > 0 && (
        <ul className="max-h-64 divide-y divide-line-subtle overflow-y-auto rounded-[--radius-md] border border-line-subtle">
          {data.entries.map((entry) => (
            <li key={entry.path}>
              <button
                type="button"
                className="flex w-full items-center gap-2 px-3 py-2 text-left text-[12px] text-ink transition-ui hover:bg-surface-sunken"
                onClick={() => setPath(entry.path)}
              >
                <FolderIcon className="h-3.5 w-3.5 shrink-0 text-accent" />
                <span className="min-w-0 flex-1 truncate">{entry.name}</span>
                <ChevronRightIcon className="h-3 w-3 shrink-0 text-ink-subtle" />
              </button>
            </li>
          ))}
        </ul>
      )}
      {data?.truncated && (
        <p className="text-[10px] text-ink-subtle">{t("folderPicker.truncated")}</p>
      )}
      <div className="flex justify-end gap-2 border-t border-line-subtle pt-3">
        <button
          type="button"
          className="a-btn a-btn-primary !py-1 text-[11px]"
          disabled={!data?.path}
          onClick={() => data?.path && onSelect(data.path)}
        >
          {t("folderPicker.selectCurrent")}
        </button>
      </div>
    </div>
  );
}

export function FolderPickerButton({
  label,
  onPick,
  disabled = false,
  scope = "user",
  className,
}: {
  label?: string;
  onPick: (path: string) => void;
  disabled?: boolean;
  scope?: "user" | "server";
  className?: string;
}) {
  const { t } = useI18n();
  const [busy, setBusy] = useState(false);
  const [browserOpen, setBrowserOpen] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const pick = async () => {
    if (disabled || busy) return;
    setBusy(true);
    setError(null);
    try {
      const result = await buildAPI.pickFolder();
      if (result.status === "selected" && result.path) {
        onPick(result.path);
      }
    } catch (err) {
      if (shouldFallbackToFolderBrowser(err)) {
        setBrowserOpen(true);
      } else {
        setError(
          err instanceof Error && err.message
            ? err.message
            : t("folderPicker.unavailable"),
        );
      }
    } finally {
      setBusy(false);
    }
  };

  return (
    <span className={`inline-flex flex-col gap-1 ${className ?? ""}`}>
      <span className="inline-flex flex-wrap items-center gap-2">
        <button
          type="button"
          className="a-btn a-btn-outline !py-1 text-[11px]"
          disabled={disabled || busy}
          onClick={() => void pick()}
        >
          <FolderIcon className="h-3.5 w-3.5" />
          {busy ? t("folderPicker.opening") : label || t("folderPicker.choose")}
        </button>
        <button
          type="button"
          className="text-[10px] text-ink-subtle underline underline-offset-2 hover:text-accent-ink disabled:opacity-50"
          disabled={disabled || busy}
          onClick={() => setBrowserOpen(true)}
        >
          {t("folderPicker.browseServer")}
        </button>
      </span>
      {error && <ErrorNotice message={error} />}
      <Modal
        open={browserOpen}
        onClose={() => setBrowserOpen(false)}
        title={t("folderPicker.browserTitle")}
        width="max-w-lg"
        footer={
          <div className="flex justify-end">
            <button
              type="button"
              className="a-btn a-btn-outline !py-1 text-[11px]"
              onClick={() => setBrowserOpen(false)}
            >
              {t("common.cancel")}
            </button>
          </div>
        }
      >
        <FolderBrowserBody
          scope={scope}
          onSelect={(path) => {
            setBrowserOpen(false);
            onPick(path);
          }}
        />
      </Modal>
    </span>
  );
}
