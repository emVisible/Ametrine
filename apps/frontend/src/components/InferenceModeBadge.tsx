// src/components/InferenceModeBadge.tsx
// 聊天页顶部的推理来源标识：用户需要知道这句话是本地模型答的还是远端 Provider 答的。
// 数据来自 /api/current 的 inference_mode / inference_models（管理台切换模式后会失效重取）。
import { useCurrentUser } from "../hooks/useAuth";
import { useI18n } from "../i18n/context";
import { StatusBadge } from "./ui";

export function InferenceModeBadge() {
  const { t } = useI18n();
  const { data: user } = useCurrentUser();
  const remote = user?.inference_mode === "remote";
  const llm = user?.inference_models?.llm;
  const label = remote
    ? t("chat.remoteModelBadge")
    : t("chat.localModelBadge");
  const model = llm?.model || t("chat.modelUnbound");
  const provider = llm?.provider_name || "";
  const unbound = !llm?.model;
  const title = [t("chat.modelSource"), label, provider, model]
    .filter(Boolean)
    .join(" · ");
  return (
    <span
      className="inline-flex min-w-0 items-center gap-1.5 text-[11px] text-ink-subtle"
      title={title}
    >
      <StatusBadge tone={unbound ? "warning" : remote ? "accent" : "neutral"} dot>
        {label}
      </StatusBadge>
      <span className="truncate text-ink-muted">
        {provider ? `${provider} · ` : ""}
        {model}
      </span>
    </span>
  );
}

/** 聊天页顶部的一条细栏：左边说明这是当前推理来源，右边是 本地/远端 标识 + 模型名。 */
export function InferenceModeBar() {
  const { t } = useI18n();
  return (
    <div className="flex shrink-0 items-center justify-between gap-3 border-b border-line-subtle bg-surface-sunken px-4 py-1.5">
      <span className="text-[11px] text-ink-subtle">{t("chat.modelSource")}</span>
      <InferenceModeBadge />
    </div>
  );
}
