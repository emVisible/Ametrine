import type { AttachmentMeta, UploadedAttachment } from "../api/attachments";
import { CloseIcon, FileIcon, Spinner } from "./icons";
import { useI18n } from "../i18n/context";

function formatBytes(size?: number | null): string {
  if (size == null || size <= 0) return "";
  if (size < 1024) return `${size} B`;
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`;
  return `${(size / (1024 * 1024)).toFixed(1)} MB`;
}

export function AttachmentChips({
  items,
  uploading = 0,
  onRemove,
  compact = false,
}: {
  items: (UploadedAttachment | AttachmentMeta)[];
  uploading?: number;
  onRemove?: (index: number) => void;
  compact?: boolean;
}) {
  const { t } = useI18n();
  if (items.length === 0 && uploading === 0) return null;
  return (
    <div className={`flex flex-wrap gap-1.5 ${compact ? "mt-2" : ""}`}>
      {items.map((item, index) => (
        <span
          key={`${item.name}-${index}`}
          className="inline-flex max-w-full items-center gap-1.5 rounded-[--radius-sm] border border-line-subtle bg-surface-sunken px-2 py-1 text-[11px] text-ink-muted"
          title={`${item.name}${item.truncated ? ` · ${t("chat.attachmentTruncated")}` : ""}`}
        >
          {item.kind === "image" && "data" in item && item.data ? (
            <img
              src={`data:${item.mime_type || "image/png"};base64,${item.data}`}
              alt=""
              className="h-6 w-6 shrink-0 rounded object-cover"
            />
          ) : (
            <FileIcon className="h-3.5 w-3.5 shrink-0 text-ink-subtle" />
          )}
          <span className="min-w-0 max-w-[14rem] truncate">{item.name}</span>
          {formatBytes(item.size) && (
            <span className="shrink-0 text-[10px] text-ink-subtle">{formatBytes(item.size)}</span>
          )}
          {item.truncated && (
            <span className="shrink-0 text-[10px] text-warning" title={t("chat.attachmentTruncated")}>
              !
            </span>
          )}
          {onRemove && (
            <button
              type="button"
              onClick={() => onRemove(index)}
              aria-label={t("chat.removeAttachment", { name: item.name })}
              className="shrink-0 rounded p-0.5 text-ink-subtle hover:bg-danger-soft hover:text-danger"
            >
              <CloseIcon className="h-3 w-3" />
            </button>
          )}
        </span>
      ))}
      {uploading > 0 && (
        <span className="inline-flex items-center gap-1.5 rounded-[--radius-sm] border border-line-subtle bg-surface-sunken px-2 py-1 text-[11px] text-ink-subtle">
          <Spinner className="h-3 w-3" />
          {t("chat.attachmentUploading")}
        </span>
      )}
    </div>
  );
}
