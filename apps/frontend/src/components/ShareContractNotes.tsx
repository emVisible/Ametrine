// src/components/ShareContractNotes.tsx
// 共享合同协作批注：project/agent_task 生效合同内两侧成员批注与提供方决议。
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  shareAPI,
  type ShareContract,
  type ShareNoteKind,
  type ShareNoteStatus,
} from "../api/share";
import { useToast } from "../hooks/useToast";
import { useI18n } from "../i18n/context";
import type { MsgKey } from "../i18n";
import { StatusBadge, TextArea } from "./ui";

const NOTE_STATUS_KEY: Record<ShareNoteStatus, MsgKey> = {
  open: "share.collabStatusOpen",
  accepted: "share.collabStatusAccepted",
  declined: "share.collabStatusDeclined",
};

function noteStatusTone(status: ShareNoteStatus) {
  if (status === "accepted") return "success" as const;
  if (status === "declined") return "danger" as const;
  return "warning" as const;
}

function formatTime(raw?: string | null) {
  if (!raw) return "—";
  return raw.replace("T", " ").slice(0, 16);
}

export function ShareContractNotes({
  contract,
  canManage,
  isOwnerSide,
}: {
  contract: ShareContract;
  canManage: boolean;
  isOwnerSide: boolean;
}) {
  const { t } = useI18n();
  const { toast } = useToast();
  const queryClient = useQueryClient();
  const [expanded, setExpanded] = useState(false);
  const [kind, setKind] = useState<ShareNoteKind>("suggestion");
  const [body, setBody] = useState("");

  const notesQ = useQuery({
    queryKey: ["share", "notes", contract.id],
    queryFn: () => shareAPI.listNotes(contract.id),
    enabled: expanded,
    staleTime: 5_000,
  });

  const invalidate = () =>
    queryClient.invalidateQueries({ queryKey: ["share", "notes", contract.id] });

  const createNote = useMutation({
    mutationFn: () =>
      shareAPI.createNote(contract.id, { kind, body: body.trim() }),
    onSuccess: () => {
      setBody("");
      invalidate();
      toast(t("share.collabSubmitted"), "success");
    },
    onError: (error: Error) =>
      toast(t("share.collabActionFailed", { msg: error.message }), "error"),
  });

  const resolveNote = useMutation({
    mutationFn: (vars: {
      noteId: string;
      decision: "accepted" | "declined";
    }) => shareAPI.resolveNote(contract.id, vars.noteId, vars.decision),
    onSuccess: (_data, vars) => {
      invalidate();
      toast(
        t(
          vars.decision === "accepted"
            ? "share.collabAccepted"
            : "share.collabDeclined",
        ),
        "success",
      );
    },
    onError: (error: Error) =>
      toast(t("share.collabActionFailed", { msg: error.message }), "error"),
  });

  const notes = notesQ.data?.notes ?? [];

  return (
    <div className="rounded-[--radius-md] border border-line-subtle bg-surface-sunken/40 px-3 py-2">
      <button
        type="button"
        className="a-btn a-btn-ghost !py-1 text-[11px]"
        onClick={() => setExpanded((value) => !value)}
        aria-expanded={expanded}
      >
        {expanded ? t("share.collabHide") : t("share.collabToggle")}
      </button>
      {expanded && (
        <div className="mt-2 space-y-2">
          {notesQ.isLoading && (
            <p className="text-[11px] text-ink-subtle">{t("share.collabLoading")}</p>
          )}
          {notesQ.error && (
            <p className="text-[11px] text-danger">
              {t("share.collabLoadFailed", {
                msg: (notesQ.error as Error).message,
              })}
            </p>
          )}
          {!notesQ.isLoading && !notesQ.error && notes.length === 0 && (
            <p className="text-[11px] text-ink-subtle">{t("share.collabEmpty")}</p>
          )}
          {notes.length > 0 && (
            <ul className="space-y-1.5">
              {notes.map((note) => (
                <li
                  key={note.id}
                  className="rounded-[--radius-sm] border border-line-subtle bg-surface px-2.5 py-2"
                >
                  <div className="flex flex-wrap items-center gap-1.5 text-[10px] text-ink-subtle">
                    <span className="font-medium text-ink-muted">
                      {t(
                        note.author_side === "owner"
                          ? "share.collabSideOwner"
                          : "share.collabSideGrantee",
                      )}
                    </span>
                    <span>
                      {t(
                        note.kind === "suggestion"
                          ? "share.collabKindSuggestion"
                          : "share.collabKindComment",
                      )}
                    </span>
                    <StatusBadge tone={noteStatusTone(note.status)}>
                      {t(NOTE_STATUS_KEY[note.status])}
                    </StatusBadge>
                    <span className="ml-auto">{formatTime(note.created_at)}</span>
                  </div>
                  <p className="mt-1 whitespace-pre-wrap break-words text-[11px] leading-relaxed text-ink">
                    {note.body}
                  </p>
                  {isOwnerSide &&
                    canManage &&
                    note.author_side === "grantee" &&
                    note.status === "open" && (
                      <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
                        <button
                          type="button"
                          className="a-btn a-btn-primary !py-0.5 text-[10px]"
                          disabled={resolveNote.isPending}
                          onClick={() =>
                            resolveNote.mutate({
                              noteId: note.id,
                              decision: "accepted",
                            })
                          }
                        >
                          {t("share.collabAccept")}
                        </button>
                        <button
                          type="button"
                          className="a-btn a-btn-outline !py-0.5 text-[10px]"
                          disabled={resolveNote.isPending}
                          onClick={() =>
                            resolveNote.mutate({
                              noteId: note.id,
                              decision: "declined",
                            })
                          }
                        >
                          {t("share.collabDecline")}
                        </button>
                      </div>
                    )}
                </li>
              ))}
            </ul>
          )}
          <div className="space-y-1.5">
            <div className="flex flex-wrap items-center gap-1.5">
              {(["suggestion", "comment"] as const).map((value) => (
                <button
                  key={value}
                  type="button"
                  className={
                    kind === value
                      ? "a-btn a-btn-primary !py-0.5 text-[10px]"
                      : "a-btn a-btn-outline !py-0.5 text-[10px]"
                  }
                  onClick={() => setKind(value)}
                >
                  {t(
                    value === "suggestion"
                      ? "share.collabKindSuggestion"
                      : "share.collabKindComment",
                  )}
                </button>
              ))}
            </div>
            <TextArea
              label={t("share.collabInputLabel")}
              placeholder={t("share.collabPlaceholder")}
              value={body}
              onChange={(e) => setBody(e.target.value)}
              rows={2}
            />
            <div className="flex justify-end">
              <button
                type="button"
                className="a-btn a-btn-primary !py-1 text-[11px]"
                disabled={createNote.isPending || !body.trim()}
                onClick={() => createNote.mutate()}
              >
                {createNote.isPending
                  ? t("share.collabSubmitting")
                  : t("share.collabSubmit")}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
