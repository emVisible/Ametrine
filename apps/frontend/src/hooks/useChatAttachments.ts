import { useCallback, useState } from "react";
import {
  attachmentMeta,
  uploadChatAttachment,
  type UploadedAttachment,
} from "../api/attachments";
import type { AttachmentPayload } from "../api/chat";
import { useI18n } from "../i18n/context";
import { useToast } from "./useToast";

export const MAX_CHAT_ATTACHMENTS = 6;

export function attachmentPayload(items: UploadedAttachment[]): AttachmentPayload[] {
  return items.map(({ name, kind, text, data, mime_type, size, truncated }) => ({
    name,
    kind,
    text,
    data,
    mime_type,
    size,
    truncated,
  }));
}

/** 附件上传状态与错误处理；正文只留在当前页面，不写进会话历史。 */
export function useChatAttachments() {
  const [attachments, setAttachments] = useState<UploadedAttachment[]>([]);
  const [uploading, setUploading] = useState(0);
  const { t } = useI18n();
  const { toast } = useToast();

  const addFiles = useCallback(
    async (files: File[]) => {
      const room = Math.max(0, MAX_CHAT_ATTACHMENTS - attachments.length);
      if (room === 0) {
        toast(t("chat.attachmentLimit"), "warning");
        return;
      }
      const chosen = files.slice(0, room);
      setUploading((count) => count + chosen.length);
      await Promise.all(
        chosen.map(async (file) => {
          try {
            const uploaded = await uploadChatAttachment(file);
            setAttachments((items) => [...items, uploaded]);
          } catch (error) {
            toast((error as Error).message, "error");
          } finally {
            setUploading((count) => Math.max(0, count - 1));
          }
        }),
      );
    },
    [attachments.length, t, toast],
  );

  const removeAttachment = useCallback((index: number) => {
    setAttachments((items) => items.filter((_, position) => position !== index));
  }, []);

  const clearAttachments = useCallback(() => setAttachments([]), []);

  return {
    attachments,
    uploading,
    addFiles,
    removeAttachment,
    clearAttachments,
    meta: attachmentMeta(attachments),
  };
}
