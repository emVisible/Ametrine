import { randomUUID } from "expo-crypto";
import { useEffect, useRef, useState } from "react";
import {
  KeyboardAvoidingView,
  Modal,
  Platform,
  Pressable,
  ScrollView,
  StyleSheet,
  Text,
  View,
} from "react-native";
import { SafeAreaView } from "react-native-safe-area-context";
import type { MobileTaskDetail } from "../api/contracts";
import {
  approvalLabel,
  buildDispatchBody,
  defaultProjectLabel,
  dispatchTargetSummary,
  presetChoices,
  presetLabel,
  type DispatchApprovalPolicy,
  type DispatchDraft,
  type DispatchTargetMode,
} from "../helpers/dispatch";
import {
  useDispatchOptionsQuery,
  useDispatchTask,
  useMemoryRecallQuery,
} from "../hooks/queries";
import { useI18n } from "../i18n";
import { radii, spacing, useThemeColors } from "../theme";
import { ChevronDownIcon, ChevronRightIcon, CloseIcon } from "./icons";
import { AppButton, InlineError, TextField } from "./ui";

function ChoiceChip({
  label,
  active,
  onPress,
  disabled = false,
}: {
  label: string;
  active: boolean;
  onPress: () => void;
  disabled?: boolean;
}) {
  const colors = useThemeColors();
  return (
    <Pressable
      accessibilityRole="button"
      accessibilityState={{ selected: active, disabled }}
      disabled={disabled}
      onPress={onPress}
      style={[
        styles.chip,
        {
          borderColor: active ? colors.accent : colors.line,
          backgroundColor: active ? colors.accentSoft : colors.surface,
        },
      ]}
    >
      <Text
        style={[
          styles.chipText,
          {
            color: active ? colors.accentInk : colors.inkMuted,
            fontWeight: active ? "600" : "500",
          },
        ]}
      >
        {label}
      </Text>
    </Pressable>
  );
}

/** 一句话派发表单：目标必填，项目/契约/审批默认值可见可改，高级项折叠。 */
export function DispatchSheet({
  onClose,
  onDispatched,
}: {
  onClose: () => void;
  onDispatched: (task: MobileTaskDetail) => void;
}) {
  const { t } = useI18n();
  const colors = useThemeColors();
  const optionsQuery = useDispatchOptionsQuery();
  const dispatch = useDispatchTask();
  const options = optionsQuery.data;

  const [goal, setGoal] = useState("");
  const [title, setTitle] = useState("");
  const [acceptanceText, setAcceptanceText] = useState(() =>
    t("dispatch.acceptanceDefault"),
  );
  const [projectId, setProjectId] = useState("");
  const [preset, setPreset] = useState("");
  const [approvalPolicy, setApprovalPolicy] =
    useState<DispatchApprovalPolicy>("standard");
  const [dispatchMode, setDispatchMode] = useState<DispatchTargetMode>("auto");
  const [sessionId, setSessionId] = useState("");
  const [advanced, setAdvanced] = useState(false);
  const [debouncedGoal, setDebouncedGoal] = useState("");
  const [excludedMemoryIds, setExcludedMemoryIds] = useState<Set<string>>(
    () => new Set(),
  );
  // 失败重试复用同一 request_id；用户改动字段后清空，下一次提交重新生成。
  const requestIdRef = useRef<string | null>(null);
  const markDirty = () => {
    requestIdRef.current = null;
  };

  useEffect(() => {
    const timer = setTimeout(() => setDebouncedGoal(goal.trim()), 300);
    return () => clearTimeout(timer);
  }, [goal]);
  const goalTrimmed = goal.trim();
  const memorySynced =
    goalTrimmed.length >= 4 && debouncedGoal === goalTrimmed;
  const memoryQuery = useMemoryRecallQuery(debouncedGoal);
  const memoryItems = memorySynced ? memoryQuery.data?.items ?? [] : [];
  const memoryLoading =
    goalTrimmed.length >= 4 &&
    (!memorySynced || memoryQuery.isFetching);
  const memoryError = memorySynced && memoryQuery.isError;
  const selectedMemoryIds = memoryItems
    .filter((item) => !excludedMemoryIds.has(item.event_id))
    .map((item) => item.event_id);
  const toggleMemory = (eventId: string) => {
    markDirty();
    setExcludedMemoryIds((current) => {
      const next = new Set(current);
      if (next.has(eventId)) next.delete(eventId);
      else next.add(eventId);
      return next;
    });
  };

  const workspaces = options?.workspaces ?? [];
  const activeProjectId = projectId || options?.default_workspace_id || "";
  const activeWorkspaceOption = workspaces.find((item) => item.id === activeProjectId);
  const projectSessions = activeWorkspaceOption?.sessions ?? [];
  const primarySession = activeWorkspaceOption?.primary_session ?? null;
  const activeSessionId =
    sessionId || primarySession?.id || projectSessions[0]?.id || "";
  const hasReusableSession =
    projectSessions.length > 0 || primarySession !== null;
  const activePreset = preset || options?.default_preset || "standard";
  const presetList = presetChoices(options);
  const projectName = defaultProjectLabel(
    options,
    activeProjectId,
    t("dispatch.defaultProject"),
  );
  const summary = t("dispatch.summary", {
    project: projectName,
    preset: presetLabel(activePreset, t),
    policy: approvalLabel(approvalPolicy, t),
  });
  const targetSummary = dispatchTargetSummary(
    options,
    activeProjectId,
    dispatchMode,
    activeSessionId,
    t,
  );
  const pending = dispatch.isPending;
  const errorMessage = dispatch.error ? (dispatch.error as Error).message : null;
  const canSubmit = !!goal.trim() && !pending;

  const submit = () => {
    const draft: DispatchDraft = {
      goal,
      title,
      acceptanceText,
      projectId: activeProjectId,
      preset: activePreset,
      approvalPolicy,
      memoryEventIds: selectedMemoryIds,
      dispatchMode,
      sessionId: dispatchMode === "existing_session" ? activeSessionId : undefined,
    };
    const requestId = requestIdRef.current ?? randomUUID();
    requestIdRef.current = requestId;
    const body = buildDispatchBody(draft, requestId);
    if (!body) return;
    dispatch.mutate(body, {
      onSuccess: (task) => {
        requestIdRef.current = null;
        onDispatched(task);
      },
    });
  };

  return (
    <Modal
      visible
      transparent
      animationType="slide"
      onRequestClose={onClose}
    >
      <View style={styles.modalRoot}>
        <Pressable
          style={StyleSheet.absoluteFill}
          accessibilityRole="button"
          accessibilityLabel={t("close")}
          onPress={onClose}
        />
        <KeyboardAvoidingView
          behavior={Platform.OS === "ios" ? "padding" : undefined}
          style={styles.sheetWrap}
          pointerEvents="box-none"
        >
          <SafeAreaView
            edges={["bottom"]}
            style={[styles.sheet, { backgroundColor: colors.surface }]}
            testID="dispatch-sheet"
          >
            <View style={styles.header}>
              <View style={{ flex: 1, minWidth: 0 }}>
                <Text style={[styles.title, { color: colors.ink }]}>
                  {t("dispatch.title")}
                </Text>
                <Text style={[styles.subtitle, { color: colors.inkSubtle }]}>
                  {t("dispatch.hint")}
                </Text>
              </View>
              <Pressable
                accessibilityRole="button"
                accessibilityLabel={t("close")}
                onPress={onClose}
                hitSlop={8}
                style={styles.closeButton}
              >
                <CloseIcon size={18} color={colors.inkMuted} />
              </Pressable>
            </View>

            <ScrollView
              contentContainerStyle={styles.content}
              keyboardShouldPersistTaps="handled"
            >
              <TextField
                label={t("dispatch.goalLabel")}
                value={goal}
                onChangeText={(value) => {
                  markDirty();
                  setGoal(value);
                  setExcludedMemoryIds(new Set());
                }}
                placeholder={t("dispatch.goalPlaceholder")}
                multiline
                autoFocus
                inputStyle={styles.multiline}
                editable={!pending}
              />

              {goalTrimmed.length >= 4 ? (
                <View
                  testID="dispatch-memory"
                  style={[
                    styles.memoryBox,
                    { borderColor: colors.line, backgroundColor: colors.surfaceSunken },
                  ]}
                >
                  <Text style={[styles.fieldLabel, { color: colors.inkMuted, marginTop: 0 }]}>
                    {t("dispatch.memoryLabel")}
                  </Text>
                  {memoryLoading && memoryItems.length === 0 ? (
                    <Text style={[styles.memoryNote, { color: colors.inkSubtle }]}>
                      {t("dispatch.memoryLoading")}
                    </Text>
                  ) : memoryError && memoryItems.length === 0 ? (
                    <Text style={[styles.memoryNote, { color: colors.inkSubtle }]}>
                      {t("dispatch.memoryFailed")}
                    </Text>
                  ) : memoryItems.length === 0 ? (
                    <Text style={[styles.memoryNote, { color: colors.inkSubtle }]}>
                      {t("dispatch.memoryEmpty")}
                    </Text>
                  ) : (
                    <>
                      {memoryItems.map((item) => {
                        const checked = !excludedMemoryIds.has(item.event_id);
                        return (
                          <Pressable
                            key={item.event_id}
                            accessibilityRole="checkbox"
                            accessibilityLabel={item.excerpt}
                            accessibilityState={{ checked }}
                            onPress={() => toggleMemory(item.event_id)}
                            style={styles.memoryRow}
                          >
                            <View
                              style={[
                                styles.checkbox,
                                {
                                  borderColor: checked ? colors.accent : colors.line,
                                  backgroundColor: checked
                                    ? colors.accent
                                    : "transparent",
                                },
                              ]}
                            >
                              {checked ? (
                                <Text
                                  style={{
                                    color: colors.surface,
                                    fontSize: 10,
                                    fontWeight: "700",
                                    lineHeight: 12,
                                  }}
                                >
                                  ✓
                                </Text>
                              ) : null}
                            </View>
                            <View style={{ flex: 1, minWidth: 0 }}>
                              <Text
                                style={{
                                  color: colors.ink,
                                  fontSize: 12,
                                  lineHeight: 17,
                                }}
                              >
                                {item.excerpt}
                              </Text>
                              <Text style={{ color: colors.inkSubtle, fontSize: 10 }}>
                                {item.event_id}
                              </Text>
                            </View>
                          </Pressable>
                        );
                      })}
                      <Text style={[styles.memoryNote, { color: colors.inkSubtle }]}>
                        {t("dispatch.memoryHint")}
                      </Text>
                    </>
                  )}
                </View>
              ) : null}

              <Text style={[styles.fieldLabel, { color: colors.inkMuted }]}>
                {t("dispatch.projectLabel")}
              </Text>
              <View style={styles.chips}>
                {workspaces.length ? (
                  workspaces.map((workspace) => (
                    <ChoiceChip
                      key={workspace.id}
                      label={workspace.name}
                      active={activeProjectId === workspace.id}
                      onPress={() => {
                        markDirty();
                        setProjectId(workspace.id);
                        const nextPrimary = workspace.primary_session?.id || "";
                        const nextSessions = workspace.sessions ?? [];
                        setSessionId(nextPrimary || nextSessions[0]?.id || "");
                        if (
                          dispatchMode === "existing_session" &&
                          !nextPrimary &&
                          nextSessions.length === 0
                        ) {
                          setDispatchMode("auto");
                        }
                      }}
                    />
                  ))
                ) : (
                  <ChoiceChip
                    label={t("dispatch.defaultProject")}
                    active
                    onPress={() => {}}
                  />
                )}
              </View>

              <Text style={[styles.fieldLabel, { color: colors.inkMuted }]}>
                {t("dispatch.targetLabel")}
              </Text>
              <View style={styles.chips}>
                <ChoiceChip
                  label={t("dispatch.targetAuto")}
                  active={dispatchMode === "auto"}
                  onPress={() => {
                    markDirty();
                    setDispatchMode("auto");
                  }}
                />
                <ChoiceChip
                  label={t("dispatch.targetExisting")}
                  active={dispatchMode === "existing_session"}
                  disabled={!hasReusableSession}
                  onPress={() => {
                    markDirty();
                    setDispatchMode("existing_session");
                    if (!activeSessionId) {
                      const fallback =
                        projectSessions[0]?.id || primarySession?.id || "";
                      setSessionId(fallback);
                    }
                  }}
                />
                <ChoiceChip
                  label={t("dispatch.targetNew")}
                  active={dispatchMode === "new_session"}
                  onPress={() => {
                    markDirty();
                    setDispatchMode("new_session");
                  }}
                />
              </View>
              {dispatchMode === "existing_session" && projectSessions.length > 1 ? (
                <View style={styles.chips}>
                  {projectSessions.map((session) => (
                    <ChoiceChip
                      key={session.id}
                      label={session.title || session.id}
                      active={activeSessionId === session.id}
                      onPress={() => {
                        markDirty();
                        setSessionId(session.id);
                      }}
                    />
                  ))}
                </View>
              ) : null}
              <Text
                testID="dispatch-target-summary"
                style={{ color: colors.inkSubtle, fontSize: 11, lineHeight: 16 }}
              >
                {targetSummary}
              </Text>

              <Text style={[styles.fieldLabel, { color: colors.inkMuted }]}>
                {t("dispatch.presetLabel")}
              </Text>
              <View style={styles.chips}>
                {presetList.map((item) => (
                  <ChoiceChip
                    key={item}
                    label={presetLabel(item, t)}
                    active={activePreset === item}
                    onPress={() => {
                      markDirty();
                      setPreset(item);
                    }}
                  />
                ))}
              </View>

              <View
                style={[
                  styles.summary,
                  {
                    backgroundColor: colors.surfaceSunken,
                    borderColor: colors.line,
                  },
                ]}
              >
                <Text
                  testID="dispatch-summary"
                  style={{ color: colors.inkMuted, fontSize: 11, lineHeight: 16 }}
                >
                  {summary}
                </Text>
              </View>

              {optionsQuery.isError ? (
                <InlineError
                  message={t("dispatch.optionsFailed", {
                    msg: (optionsQuery.error as Error).message,
                  })}
                  onRetry={() => void optionsQuery.refetch()}
                  retryLabel={t("retry")}
                />
              ) : null}

              <Pressable
                accessibilityRole="button"
                accessibilityState={{ expanded: advanced }}
                onPress={() => setAdvanced((value) => !value)}
                style={styles.advancedToggle}
              >
                {advanced ? (
                  <ChevronDownIcon size={14} color={colors.inkSubtle} />
                ) : (
                  <ChevronRightIcon size={14} color={colors.inkSubtle} />
                )}
                <Text
                  style={[styles.fieldLabel, { color: colors.inkMuted, marginTop: 0 }]}
                >
                  {t("dispatch.advanced")}
                </Text>
              </Pressable>

              {advanced ? (
                <View style={styles.advancedBody}>
                  <TextField
                    label={t("dispatch.titleLabel")}
                    value={title}
                    onChangeText={(value) => {
                      markDirty();
                      setTitle(value);
                    }}
                    placeholder={t("dispatch.titlePlaceholder")}
                    editable={!pending}
                  />
                  <TextField
                    label={t("dispatch.acceptanceLabel")}
                    value={acceptanceText}
                    onChangeText={(value) => {
                      markDirty();
                      setAcceptanceText(value);
                    }}
                    multiline
                    inputStyle={styles.multiline}
                    editable={!pending}
                  />
                  <Pressable
                    accessibilityRole="switch"
                    accessibilityLabel={t("dispatch.approvalLabel")}
                    accessibilityState={{
                      checked: approvalPolicy === "strict",
                    }}
                    onPress={() => {
                      markDirty();
                      setApprovalPolicy((value) =>
                        value === "strict" ? "standard" : "strict",
                      );
                    }}
                    style={styles.switchRow}
                  >
                    <View style={{ flex: 1, minWidth: 0 }}>
                      <Text style={[styles.switchTitle, { color: colors.ink }]}>
                        {t("dispatch.approvalStrict")}
                      </Text>
                      <Text
                        style={[styles.subtitle, { color: colors.inkSubtle }]}
                      >
                        {t("dispatch.strictHint")}
                      </Text>
                    </View>
                    <View
                      style={[
                        styles.track,
                        {
                          backgroundColor:
                            approvalPolicy === "strict"
                              ? colors.accent
                              : colors.surfaceSunken,
                          borderColor:
                            approvalPolicy === "strict"
                              ? colors.accent
                              : colors.line,
                        },
                      ]}
                    >
                      <View
                        style={[
                          styles.thumb,
                          {
                            backgroundColor: colors.surface,
                            transform: [
                              {
                                translateX:
                                  approvalPolicy === "strict" ? 16 : 0,
                              },
                            ],
                          },
                        ]}
                      />
                    </View>
                  </Pressable>
                </View>
              ) : null}

              {errorMessage ? (
                <InlineError
                  message={t("dispatch.failed", { msg: errorMessage })}
                />
              ) : null}
            </ScrollView>

            <View
              style={[styles.footer, { borderTopColor: colors.line }]}
            >
              <AppButton
                label={t("cancel")}
                variant="outline"
                onPress={onClose}
                disabled={pending}
                style={{ flex: 1 }}
              />
              <AppButton
                label={
                  pending ? t("dispatch.submitting") : t("dispatch.submit")
                }
                loading={pending}
                disabled={!canSubmit}
                onPress={submit}
                style={{ flex: 1.4 }}
              />
            </View>
          </SafeAreaView>
        </KeyboardAvoidingView>
      </View>
    </Modal>
  );
}

const styles = StyleSheet.create({
  modalRoot: {
    flex: 1,
    justifyContent: "flex-end",
    backgroundColor: "rgba(16, 18, 23, 0.5)",
  },
  sheetWrap: {
    width: "100%",
    maxHeight: "92%",
  },
  sheet: {
    borderTopLeftRadius: radii.lg,
    borderTopRightRadius: radii.lg,
    overflow: "hidden",
  },
  header: {
    flexDirection: "row",
    alignItems: "flex-start",
    gap: spacing.sm,
    paddingHorizontal: spacing.lg,
    paddingTop: spacing.md,
    paddingBottom: spacing.sm,
  },
  title: { fontSize: 18, fontWeight: "700" },
  subtitle: { fontSize: 11, lineHeight: 16, marginTop: 2 },
  closeButton: {
    width: 32,
    height: 32,
    alignItems: "center",
    justifyContent: "center",
  },
  content: {
    paddingHorizontal: spacing.lg,
    paddingBottom: spacing.lg,
    gap: spacing.sm,
  },
  multiline: {
    minHeight: 84,
    textAlignVertical: "top",
  },
  fieldLabel: {
    fontSize: 12,
    fontWeight: "600",
    marginTop: spacing.xs,
  },
  chips: {
    flexDirection: "row",
    flexWrap: "wrap",
    gap: spacing.sm,
  },
  chip: {
    minHeight: 34,
    paddingHorizontal: 12,
    borderRadius: radii.pill,
    borderWidth: StyleSheet.hairlineWidth,
    alignItems: "center",
    justifyContent: "center",
  },
  chipText: { fontSize: 12 },
  summary: {
    marginTop: spacing.xs,
    borderWidth: StyleSheet.hairlineWidth,
    borderRadius: radii.sm,
    paddingHorizontal: spacing.sm,
    paddingVertical: 8,
  },
  memoryBox: {
    borderWidth: StyleSheet.hairlineWidth,
    borderRadius: radii.sm,
    paddingHorizontal: spacing.sm,
    paddingVertical: 8,
    gap: 6,
  },
  memoryRow: {
    flexDirection: "row",
    alignItems: "flex-start",
    gap: 8,
    paddingVertical: 2,
  },
  memoryNote: {
    fontSize: 10,
    lineHeight: 15,
  },
  checkbox: {
    width: 16,
    height: 16,
    borderRadius: 4,
    borderWidth: 1.5,
    alignItems: "center",
    justifyContent: "center",
    marginTop: 1,
  },
  advancedToggle: {
    flexDirection: "row",
    alignItems: "center",
    gap: 4,
    minHeight: 36,
  },
  advancedBody: { gap: spacing.sm },
  switchRow: {
    flexDirection: "row",
    alignItems: "center",
    gap: spacing.md,
    minHeight: 44,
  },
  switchTitle: { fontSize: 13, fontWeight: "600" },
  track: {
    width: 38,
    height: 22,
    borderRadius: 11,
    borderWidth: StyleSheet.hairlineWidth,
    padding: 2,
    justifyContent: "center",
  },
  thumb: {
    width: 18,
    height: 18,
    borderRadius: 9,
  },
  footer: {
    flexDirection: "row",
    gap: spacing.sm,
    paddingHorizontal: spacing.lg,
    paddingTop: spacing.sm,
    paddingBottom: spacing.sm,
    borderTopWidth: StyleSheet.hairlineWidth,
  },
});
