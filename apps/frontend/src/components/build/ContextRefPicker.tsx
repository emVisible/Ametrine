import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { buildAPI, type BuildContextRef } from "../../api/build";
import { useI18n } from "../../i18n/context";
import {
  candidateRefs,
  contextRefKey,
  contextRefLabel,
  contextRefSecondary,
} from "../../utils/buildContext";

/** 可从知识库（库/集合/文档）与构建产物中选择显式上下文引用的列表。 */
export function ContextRefPicker({
  workspaceId,
  contextRefs,
  onAdd,
  showHeading = true,
}: {
  workspaceId?: string;
  contextRefs: BuildContextRef[];
  onAdd: (ref: BuildContextRef) => void;
  showHeading?: boolean;
}) {
  const { t } = useI18n();
  const [query, setQuery] = useState("");
  const candidates = useQuery({
    queryKey: ["build", "ref-candidates", workspaceId ?? "", query],
    queryFn: () => buildAPI.refCandidates(workspaceId, query),
    staleTime: 10_000,
  });
  const list = candidateRefs(candidates.data);
  const selectedKeys = new Set(contextRefs.map(contextRefKey));
  const groups = [
    { title: t("build.refsWorkspaceFiles"), type: "workspace_file" as const },
    { title: t("build.refsKbDatabases"), type: "kb_database" as const },
    { title: t("build.refsKbCollections"), type: "kb_collection" as const },
    { title: t("build.refsKbDocuments"), type: "kb_document" as const },
    { title: t("build.refsArtifacts"), type: "build_artifact" as const },
  ];

  return (
    <section className="space-y-2.5" data-testid="context-ref-picker">
      {showHeading && (
        <h3 className="a-section-title">{t("build.refsTitle")}</h3>
      )}
      <input
        className="a-input"
        placeholder={t("build.refsSearch")}
        value={query}
        onChange={(event) => setQuery(event.target.value)}
      />
      <p className="text-[10px] leading-relaxed text-ink-subtle">
        {t("build.refsBudgetHint")}
      </p>
      {candidates.isLoading && (
        <p className="text-[11px] text-ink-subtle">{t("common.loading")}</p>
      )}
      {candidates.isError && (
        <p role="alert" className="text-[11px] text-danger">
          {(candidates.error as Error).message}
        </p>
      )}
      {candidates.data && list.length === 0 && (
        <p className="text-[11px] text-ink-subtle">{t("build.refsEmpty")}</p>
      )}
      {groups.map((group) => {
        const items = list.filter((ref) => ref.type === group.type);
        if (items.length === 0) return null;
        return (
          <div key={group.type}>
            <h4 className="a-section-title mb-1.5">{group.title}</h4>
            <ul className="divide-y divide-line-subtle rounded-[--radius-md] border border-line-subtle">
              {items.map((ref) => {
                const selected = selectedKeys.has(contextRefKey(ref));
                const secondary = contextRefSecondary(ref);
                return (
                  <li key={contextRefKey(ref)}>
                    <button
                      type="button"
                      className="flex w-full items-start gap-2 px-3 py-2 text-left text-[11px] hover:bg-surface-sunken disabled:opacity-60"
                      disabled={selected}
                      onClick={() => onAdd(ref)}
                    >
                      <span className="min-w-0 flex-1">
                        <span className="block truncate text-ink">
                          {contextRefLabel(ref)}
                        </span>
                        {secondary && (
                          <span className="mt-0.5 block truncate font-mono text-[10px] text-ink-subtle">
                            {secondary}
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
    </section>
  );
}
