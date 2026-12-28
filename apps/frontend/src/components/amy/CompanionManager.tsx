import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  personalAPI,
  type PersonalCompanion,
} from "../../api/personal";
import { useToast } from "../../hooks/useToast";
import { useI18n } from "../../i18n/context";
import { COMPANION_COLORS } from "../../utils/companion";
import { CompanionAvatar } from "./CompanionAvatar";
import {
  EmptyState,
  ErrorState,
  Loading,
  Modal,
  Panel,
  Select,
  TextInput,
} from "../ui";
import { PlusIcon } from "../icons";

const COMPANION_COLOR_OPTIONS = COMPANION_COLORS.map((color) => ({
  value: color,
  label: color,
}));

export function CompanionManager() {
  const { t } = useI18n();
  const { toast } = useToast();
  const queryClient = useQueryClient();
  const [open, setOpen] = useState(false);
  const [editing, setEditing] = useState<PersonalCompanion | null>(null);
  const [name, setName] = useState("");
  const [tagline, setTagline] = useState("");
  const [color, setColor] = useState("rose");

  const companionsQuery = useQuery({
    queryKey: ["personal", "memory-home", "companions"],
    queryFn: () => personalAPI.companions(),
    staleTime: 30_000,
  });
  const companions = companionsQuery.data?.items ?? [];

  const refresh = () => {
    queryClient.invalidateQueries({ queryKey: ["personal", "memory-home"] });
    queryClient.invalidateQueries({ queryKey: ["personal", "memory"] });
    queryClient.invalidateQueries({ queryKey: ["amy", "threads"] });
  };

  const openCreate = () => {
    setEditing(null);
    setName("");
    setTagline("");
    setColor("rose");
    setOpen(true);
  };
  const openEdit = (companion: PersonalCompanion) => {
    setEditing(companion);
    setName(companion.name);
    setTagline(companion.tagline || "");
    setColor(companion.color || "rose");
    setOpen(true);
  };

  const save = useMutation({
    mutationFn: (payload: {
      id?: string;
      name: string;
      tagline: string;
      color: string;
    }) =>
      payload.id
        ? personalAPI.updateCompanion(payload.id, {
            name: payload.name,
            tagline: payload.tagline,
            color: payload.color,
          })
        : personalAPI.createCompanion({
            name: payload.name,
            tagline: payload.tagline,
            color: payload.color,
          }),
    onSuccess: (_result, variables) => {
      toast(
        t(
          variables.id
            ? "memoryHome.companionUpdated"
            : "memoryHome.companionCreated",
        ),
        "success",
      );
      setOpen(false);
      setEditing(null);
      refresh();
    },
    onError: (error: Error) =>
      toast(t("memoryHome.companionFailed", { msg: error.message }), "error"),
  });

  const toggleArchive = useMutation({
    mutationFn: (companion: PersonalCompanion) =>
      personalAPI.updateCompanion(companion.id, {
        archived: !companion.archived,
      }),
    onSuccess: () => {
      toast(t("memoryHome.companionUpdated"), "success");
      refresh();
    },
    onError: (error: Error) =>
      toast(t("memoryHome.companionFailed", { msg: error.message }), "error"),
  });

  return (
    <>
      <Panel
        title={t("memoryHome.companionsTitle")}
        description={t("memoryHome.companionsDesc")}
        actions={
          <button
            type="button"
            className="a-btn a-btn-outline !px-2.5 !py-1 text-[11px]"
            onClick={openCreate}
          >
            <PlusIcon className="h-3.5 w-3.5" />
            {t("memoryHome.companionAdd")}
          </button>
        }
      >
        {companionsQuery.isLoading ? (
          <Loading />
        ) : companionsQuery.isError ? (
          <ErrorState
            error={companionsQuery.error}
            onRetry={() => void companionsQuery.refetch()}
          />
        ) : companions.length ? (
          <ul className="grid gap-2 px-4 py-3 md:grid-cols-2">
            {companions.map((companion) => (
              <li
                key={companion.id}
                className="flex min-w-0 items-start gap-2.5 rounded-[--radius-lg] border border-line-subtle bg-surface px-3 py-2.5"
              >
                <CompanionAvatar companion={companion} size="sm" />
                <div className="min-w-0 flex-1">
                  <p className="flex flex-wrap items-center gap-1.5 text-[12px] font-medium text-ink">
                    <span className="truncate">{companion.name}</span>
                    {companion.is_default && (
                      <span className="rounded-full bg-accent-soft px-2 py-0.5 text-[10px] text-accent-ink">
                        {t("memoryHome.companionDefaultBadge")}
                      </span>
                    )}
                    {companion.archived && (
                      <span className="rounded-full bg-surface-sunken px-2 py-0.5 text-[10px] text-ink-subtle">
                        {t("memoryHome.companionArchivedBadge")}
                      </span>
                    )}
                  </p>
                  <p className="mt-0.5 text-[10px] text-ink-subtle">
                    {companion.space}
                  </p>
                  {companion.tagline && (
                    <p className="mt-1 break-words text-[10px] leading-relaxed text-ink-subtle">
                      {companion.tagline}
                    </p>
                  )}
                </div>
                <div className="flex shrink-0 flex-wrap justify-end gap-1">
                  <button
                    type="button"
                    className="a-btn a-btn-ghost !px-2 !py-0.5 text-[11px]"
                    onClick={() => openEdit(companion)}
                  >
                    {t("memoryHome.companionEdit")}
                  </button>
                  {!companion.is_default && (
                    <button
                      type="button"
                      className="a-btn a-btn-ghost !px-2 !py-0.5 text-[11px]"
                      disabled={toggleArchive.isPending}
                      onClick={() => toggleArchive.mutate(companion)}
                    >
                      {companion.archived
                        ? t("memoryHome.companionRestore")
                        : t("memoryHome.companionArchive")}
                    </button>
                  )}
                </div>
              </li>
            ))}
          </ul>
        ) : (
          <EmptyState title={t("memoryHome.companionsEmpty")} />
        )}
      </Panel>

      <Modal
        open={open}
        onClose={() => {
          setOpen(false);
          setEditing(null);
        }}
        title={
          editing
            ? t("memoryHome.companionEditTitle")
            : t("memoryHome.companionAdd")
        }
        description={t("memoryHome.companionModalDesc")}
        footer={
          <div className="flex justify-end gap-2">
            <button
              type="button"
              className="a-btn a-btn-ghost"
              onClick={() => {
                setOpen(false);
                setEditing(null);
              }}
            >
              {t("memoryHome.companionCancel")}
            </button>
            <button
              type="button"
              className="a-btn a-btn-primary"
              disabled={!name.trim() || save.isPending}
              onClick={() =>
                save.mutate({
                  id: editing?.id,
                  name: name.trim(),
                  tagline: tagline.trim(),
                  color,
                })
              }
            >
              {save.isPending
                ? t("common.saving")
                : t("memoryHome.companionSave")}
            </button>
          </div>
        }
      >
        <div className="space-y-3">
          <TextInput
            label={t("memoryHome.companionAddName")}
            value={name}
            maxLength={50}
            autoFocus
            onChange={(event) => setName(event.target.value)}
          />
          <TextInput
            label={t("memoryHome.companionAddTagline")}
            value={tagline}
            maxLength={500}
            onChange={(event) => setTagline(event.target.value)}
          />
          <Select
            label={t("memoryHome.companionColor")}
            value={color}
            onChange={(value) => setColor(String(value))}
            options={COMPANION_COLOR_OPTIONS}
            className="w-full"
          />
        </div>
      </Modal>
    </>
  );
}
