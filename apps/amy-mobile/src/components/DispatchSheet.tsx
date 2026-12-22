import { randomUUID } from "expo-crypto";
import { useRef, useState } from "react";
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
  presetChoices,
  presetLabel,
  type DispatchApprovalPolicy,
  type DispatchDraft,
} from "../helpers/dispatch";
import { useDispatchOptionsQuery, useDispatchTask } from "../hooks/queries";
import { useI18n } from "../i18n";
import { radii, spacing, useThemeColors } from "../theme";
import { ChevronDownIcon, ChevronRightIcon, CloseIcon } from "./icons";
import { AppButton, InlineError, TextField } from "./ui";

function ChoiceChip({
  label,
  active,
  onPress,
}: {
  label: string;
  active: boolean;
  onPress: () => void;
}) {
  const colors = useThemeColors();
  return (
    <Pressable
      accessibilityRole="button"
      accessibilityState={{ selected: active }}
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
  const [advanced, setAdvanced] = useState(false);
  // 失败重试复用同一 request_id；用户改动字段后清空，下一次提交重新生成。
  const requestIdRef = useRef<string | null>(null);
  const markDirty = () => {
    requestIdRef.current = null;
  };

  const workspaces = options?.workspaces ?? [];
  const activeProjectId = projectId || options?.default_workspace_id || "";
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
                }}
                placeholder={t("dispatch.goalPlaceholder")}
                multiline
                autoFocus
                inputStyle={styles.multiline}
                editable={!pending}
              />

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
