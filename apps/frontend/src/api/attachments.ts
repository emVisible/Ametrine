import useAuthStore from "../stores/useAuthStore";
import { API_BASE } from "./base";
import { readErrorMessage } from "./chat";

export interface UploadedAttachment {
  id: string;
  name: string;
  size: number;
  ext: string;
  kind: "text" | "image";
  mime_type: string;
  data: string;
  text: string;
  chars: number;
  truncated: boolean;
}

export interface AttachmentMeta {
  name: string;
  kind?: "text" | "image";
  mime_type?: string;
  size?: number | null;
  truncated?: boolean;
}

/** 上传一份聊天附件，返回服务端提取的文本。原文不会被 Ametrine 长期保存。 */
export async function uploadChatAttachment(file: File): Promise<UploadedAttachment> {
  const token = useAuthStore.getState().token;
  const form = new FormData();
  form.append("file", file);
  const response = await fetch(`${API_BASE}/chat/attachments`, {
    method: "POST",
    headers: token ? { Authorization: `Bearer ${token}` } : undefined,
    body: form,
  });
  if (response.status === 401) {
    useAuthStore.getState().logout();
    throw new Error("登录已过期，请重新登录");
  }
  let payload: unknown = null;
  try {
    payload = await response.json();
  } catch {
    // 非 JSON 错误页，下面用状态码兜底
  }
  if (!response.ok) {
    const detail =
      payload && typeof payload === "object"
        ? (payload as Record<string, unknown>).detail ??
          (payload as Record<string, unknown>).message
        : null;
    throw new Error(
      typeof detail === "string" && detail
        ? detail
        : `附件上传失败（HTTP ${response.status}）`,
    );
  }
  const data =
    payload && typeof payload === "object"
      ? (payload as Record<string, unknown>).data
      : null;
  if (!data || typeof data !== "object") throw new Error("附件上传返回格式异常");
  return data as UploadedAttachment;
}

export function attachmentMeta(items: UploadedAttachment[]): AttachmentMeta[] {
  return items.map((item) => ({
    name: item.name,
    kind: item.kind,
    mime_type: item.mime_type,
    size: item.size,
    truncated: item.truncated,
  }));
}

export { readErrorMessage };
