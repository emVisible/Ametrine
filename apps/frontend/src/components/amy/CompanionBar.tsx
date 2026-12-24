import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { personalAPI, type PersonalCompanion } from "../../api/personal";
import { useToast } from "../../hooks/useToast";
import { useI18n } from "../../i18n/context";
import { Panel, Select } from "../ui";

const COLORS = ["rose", "amber", "emerald", "sky", "violet", "slate"];
const COLOR_HEX: Record<string, string> = {
  rose: "#e11d48",
  amber: "#d97706",
  emerald: "#059669",
  sky: "#0284c7",
  violet: "#7c3aed",
  slate: "#64748b",
};

export function CompanionBar({
  companions,
  selected,
  onSelect,
  onChanged,
}: {
  companions: PersonalCompanion[];
  selected: string;
  onSelect: (id: string) => void;
  onChanged: () => void;
}) {
  const { t } = useI18n();
  const { toast } = useToast();
  const queryClient = useQueryClient();
  const [newName, setNewName] = useState("");
  const [newTagline, setNewTagline] = useState("");
  const [newColor, setNewColor] = useState("rose");
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editName, setEditName] = useState("");
  const [editTagline, setEditTagline] = useState("");
  const [editColor, setEditColor] = useState("rose");

  const refresh = () => {
    queryClient.invalidateQueries({ queryKey: ["personal", "memory-home"] });
    queryClient.invalidateQueries({ queryKey: ["personal", "memory"] });
    onChanged();
  };

  const create = useMutation({
    mutationFn: () =>
      personalAPI.createCompanion({
        name: newName.trim(),
        tagline: newTagline.trim(),
        color: newColor,
      }),
    onSuccess: (result) => {
      setNewName("");
      setNewTagline("");
      toast(t("memoryHome.companionCreated"), "success");
      onSelect(result.item.id);
      refresh();
    },
    onError: (error: Error) =>
      toast(t("memoryHome.companionFailed", { msg: error.message }), "error"),
  });

  const update = useMutation({
    mutationFn: (body: {
      id: string;
      name?: string;
      tagline?: string;
      color?: string;
      archived?: boolean;
    }) => {
      const { id, ...payload } = body;
      return personalAPI.updateCompanion(id, payload);
    },
    onSuccess: () => {
      setEditingId(null);
      toast(t("memoryHome.companionUpdated"), "success");
      refresh();
    },
    onError: (error: Error) =>
      toast(t("memoryHome.companionFailed", { msg: error.message }), "error"),
  });

  const active = companions.length ? companions : [
    { id: "amy", name: "Amy", tagline: "", color: "rose", space: "relationship:amy", is_default: true, archived: false },
  ];

  return (
    <Panel title={t("memoryHome.companionsTitle")} description={t("memoryHome.companionsDesc")}>
      <div className="space-y-3 px-4 py-3">
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-[11px] text-ink-subtle">{t("memoryHome.companionCurrent")}</span>
          <Select
            aria-label={t("memoryHome.companionCurrent")}
            value={selected}
            onChange={(value) => onSelect(String(value))}
            className="!w-auto min-w-36"
            options={active.map((c) => ({
              value: c.id,
              label: `${c.name}${c.archived ? ` · ${t("memoryHome.companionArchivedBadge")}` : ""}`,
            }))}
          />
        </div>

        <ul className="space-y-2">
          {active.map((c) => {
            const editing = editingId === c.id;
            return (
              <li
                key={c.id}
                className="rounded-[--radius-lg] border border-line-subtle bg-surface px-3 py-2"
              >
                {editing ? (
                  <div className="space-y-2">
                    <input
                      className="a-input !py-1 text-[12px]"
                      aria-label={t("memoryHome.companionAddName")}
                      value={editName}
                      onChange={(event) => setEditName(event.target.value)}
                    />
                    <input
                      className="a-input !py-1 text-[12px]"
                      aria-label={t("memoryHome.companionAddTagline")}
                      value={editTagline}
                      onChange={(event) => setEditTagline(event.target.value)}
                    />
                    <div className="flex flex-wrap items-center gap-2">
                      <select
                        aria-label={t("memoryHome.companionColor")}
                        className="a-input !w-auto !py-1 text-[12px]"
                        value={editColor}
                        onChange={(event) => setEditColor(event.target.value)}
                      >
                        {COLORS.map((color) => (
                          <option key={color} value={color}>
                            {color}
                          </option>
                        ))}
                      </select>
                      <button
                        type="button"
                        className="a-btn a-btn-primary !px-2.5 !py-1 text-[11px]"
                        disabled={update.isPending || !editName.trim()}
                        onClick={() =>
                          update.mutate({
                            id: c.id,
                            name: editName.trim(),
                            tagline: editTagline.trim(),
                            color: editColor,
                          })
                        }
                      >
                        {t("memoryHome.companionSave")}
                      </button>
                      <button
                        type="button"
                        className="a-btn a-btn-ghost !px-2.5 !py-1 text-[11px]"
                        onClick={() => setEditingId(null)}
                      >
                        {t("memoryHome.companionCancel")}
                      </button>
                    </div>
                  </div>
                ) : (
                  <div className="flex flex-wrap items-center gap-2">
                    <span
                      aria-hidden
                      className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full text-[11px] font-semibold text-white"
                      style={{ backgroundColor: COLOR_HEX[c.color] || COLOR_HEX.rose }}
                    >
                      {(c.name || c.id).slice(0, 1).toUpperCase()}
                    </span>
                    <div className="min-w-0 flex-1">
                      <p className="flex flex-wrap items-center gap-1.5 text-[12px] font-medium text-ink">
                        <span>{c.name}</span>
                        <span className="text-[10px] text-ink-subtle">{c.space}</span>
                        {c.is_default && (
                          <span className="rounded-full bg-accent-soft px-2 py-0.5 text-[10px] text-accent-ink">
                            {t("memoryHome.companionDefaultBadge")}
                          </span>
                        )}
                        {c.archived && (
                          <span className="rounded-full bg-surface-sunken px-2 py-0.5 text-[10px] text-ink-subtle">
                            {t("memoryHome.companionArchivedBadge")}
                          </span>
                        )}
                      </p>
                      {c.tagline && (
                        <p className="mt-0.5 break-words text-[10px] leading-relaxed text-ink-subtle">
                          {c.tagline}
                        </p>
                      )}
                    </div>
                    <button
                      type="button"
                      className="a-btn a-btn-ghost !px-2 !py-0.5 text-[11px]"
                      onClick={() => {
                        setEditingId(c.id);
                        setEditName(c.name);
                        setEditTagline(c.tagline || "");
                        setEditColor(c.color || "rose");
                      }}
                    >
                      {t("memoryHome.companionEdit")}
                    </button>
                    {!c.is_default && (
                      <button
                        type="button"
                        className="a-btn a-btn-ghost !px-2 !py-0.5 text-[11px]"
                        disabled={update.isPending}
                        onClick={() => update.mutate({ id: c.id, archived: !c.archived })}
                      >
                        {c.archived ? t("memoryHome.companionRestore") : t("memoryHome.companionArchive")}
                      </button>
                    )}
                  </div>
                )}
              </li>
            );
          })}
        </ul>

        <div className="rounded-[--radius-lg] border border-line-subtle bg-surface-sunken/40 p-3">
          <p className="text-[11px] font-medium text-ink-muted">{t("memoryHome.companionAdd")}</p>
          <div className="mt-2 flex flex-wrap items-center gap-2">
            <input
              className="a-input min-w-36 !py-1 flex-1 text-[12px]"
              aria-label={t("memoryHome.companionAddName")}
              placeholder={t("memoryHome.companionAddName")}
              value={newName}
              onChange={(event) => setNewName(event.target.value.slice(0, 50))}
            />
            <input
              className="a-input min-w-48 !py-1 flex-[2] text-[12px]"
              aria-label={t("memoryHome.companionAddTagline")}
              placeholder={t("memoryHome.companionAddTagline")}
              value={newTagline}
              onChange={(event) => setNewTagline(event.target.value.slice(0, 500))}
            />
            <select
              aria-label={t("memoryHome.companionColor")}
              className="a-input !w-auto !py-1 text-[12px]"
              value={newColor}
              onChange={(event) => setNewColor(event.target.value)}
            >
              {COLORS.map((color) => (
                <option key={color} value={color}>
                  {color}
                </option>
              ))}
            </select>
            <button
              type="button"
              className="a-btn a-btn-primary !py-1 text-[11px]"
              disabled={!newName.trim() || create.isPending}
              onClick={() => create.mutate()}
            >
              {t("memoryHome.companionAdd")}
            </button>
          </div>
        </div>
      </div>
    </Panel>
  );
}
