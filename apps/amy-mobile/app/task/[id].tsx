import { Redirect, useLocalSearchParams } from "expo-router";
import { useState } from "react";
import {
  Alert,
  KeyboardAvoidingView,
  Modal,
  Platform,
  Pressable,
  RefreshControl,
  ScrollView,
  StyleSheet,
  Text,
  TextInput,
  View,
} from "react-native";
import { SafeAreaView } from "react-native-safe-area-context";
import { AttentionCard } from "../../src/components/AttentionCard";
import {
  BellIcon,
  CheckIcon,
  ClockIcon,
  FileIcon,
  PlayIcon,
  RefreshIcon,
  SendIcon,
  ShieldIcon,
  SparkIcon,
  StopIcon,
  WarningIcon,
} from "../../src/components/icons";
import {
  AppButton,
  Badge,
  Card,
  ErrorBox,
  InlineError,
  SectionHeader,
  SkeletonCard,
} from "../../src/components/ui";
import { AmyApiError } from "../../src/api/client";
import type { MobileArtifact, MobileControlBody } from "../../src/api/contracts";
import {
  artifactTitle,
  formatArtifactSize,
} from "../../src/helpers/artifacts";
import {
  formatLocalTime,
  isControlAction,
  reportStateKey,
  stageKey,
  stageTone,
} from "../../src/helpers/pairing";
import {
  useArtifactContentQuery,
  useControlTask,
  useRespondAttention,
  useTaskArtifactsQuery,
  useTaskQuery,
} from "../../src/hooks/queries";
import { useI18n } from "../../src/i18n";
import { useSession } from "../../src/session/store";
import { radii, spacing, useThemeColors } from "../../src/theme";

function controlLabel(
  action: string,
  t: ReturnType<typeof useI18n>["t"],
): string {
  switch (action) {
    case "continue":
      return t("task.actionContinue");
    case "retry":
      return t("task.actionRetry");
    case "stop":
      return t("task.actionStop");
    case "steer":
      return t("task.actionSteer");
    case "done":
      return t("task.actionDone");
    default:
      return action;
  }
}

function controlIcon(action: string, color: string, size = 16) {
  switch (action) {
    case "continue":
      return <PlayIcon size={size} color={color} />;
    case "retry":
      return <RefreshIcon size={size} color={color} />;
    case "stop":
      return <StopIcon size={size} color={color} />;
    case "done":
      return <CheckIcon size={size} color={color} />;
    case "steer":
      return <SendIcon size={size} color={color} />;
    default:
      return undefined;
  }
}

export default function TaskDetailScreen() {
  const { t } = useI18n();
  const colors = useThemeColors();
  const params = useLocalSearchParams<{ id?: string }>();
  const taskId = typeof params.id === "string" ? params.id : undefined;
  const token = useSession((state) => state.token);
  const task = useTaskQuery(taskId);
  const artifacts = useTaskArtifactsQuery(taskId);
  const [viewingArtifact, setViewingArtifact] = useState<MobileArtifact | null>(
    null,
  );
  const artifactContent = useArtifactContentQuery(
    taskId,
    viewingArtifact?.id ?? null,
  );
  const control = useControlTask();
  const respond = useRespondAttention();
  const [steerText, setSteerText] = useState("");
  const [waiverReason, setWaiverReason] = useState("");
  const [refreshing, setRefreshing] = useState(false);

  if (!token) return <Redirect href="/pair" />;

  const detail = task.data;
  const notFound =
    task.error instanceof AmyApiError && task.error.status === 404;
  const pendingAction = control.isPending
    ? control.variables?.body.action
    : undefined;

  const refresh = async () => {
    setRefreshing(true);
    try {
      await Promise.all([task.refetch(), artifacts.refetch()]);
    } finally {
      setRefreshing(false);
    }
  };

  const runControl = (body: MobileControlBody, onSuccess?: () => void) => {
    if (!taskId) return;
    control.mutate({ taskId, body }, onSuccess ? { onSuccess } : {});
  };

  const askStop = () => {
    Alert.alert(
      t("task.stopConfirmTitle"),
      t("task.stopConfirmMessage"),
      [
        { text: t("cancel"), style: "cancel" },
        {
          text: t("task.stopConfirm"),
          style: "destructive",
          onPress: () => runControl({ action: "stop" }),
        },
      ],
    );
  };

  const submitSteer = () => {
    const text = steerText.trim();
    if (!text || control.isPending) return;
    runControl({ action: "steer", text }, () => setSteerText(""));
  };

  const submitWaiver = () => {
    const reason = waiverReason.trim();
    if (!reason || control.isPending) return;
    runControl(
      {
        action: "done",
        meta: { preflight_override_reason: reason },
      },
      () => setWaiverReason(""),
    );
  };

  if (task.isLoading && !detail) {
    return (
      <SafeAreaView
        style={[styles.safe, { backgroundColor: colors.canvas }]}
        edges={["bottom"]}
      >
        <View style={styles.content}>
          <SkeletonCard lines={3} />
          <SkeletonCard lines={2} />
          <SkeletonCard lines={2} />
        </View>
      </SafeAreaView>
    );
  }

  if (task.isError && !detail) {
    return (
      <SafeAreaView
        style={[styles.safe, { backgroundColor: colors.canvas }]}
        edges={["bottom"]}
      >
        <View style={{ padding: spacing.lg }}>
          <ErrorBox
            message={
              notFound
                ? t("task.notFound")
                : t("task.loadFailed", {
                    msg: (task.error as Error).message,
                  })
            }
            onRetry={() => void task.refetch()}
            retryLabel={t("retry")}
          />
        </View>
      </SafeAreaView>
    );
  }

  if (!detail) return null;

  const actions = (detail.allowed_actions || []).filter(isControlAction);
  const preflightFailed = !!detail.preflight && !detail.preflight.ok;
  const reportKey = reportStateKey(detail.latest_report?.state);
  const pendingAttentions = detail.pending_attention
    ? [detail.pending_attention]
    : detail.attentions.filter((item) => item.status === "pending");
  const artifactItems = artifacts.data?.items ?? [];

  return (
    <SafeAreaView
      style={[styles.safe, { backgroundColor: colors.canvas }]}
      edges={["bottom"]}
    >
      <KeyboardAvoidingView
        style={{ flex: 1 }}
        behavior={Platform.OS === "ios" ? "padding" : undefined}
      >
        <ScrollView
          contentContainerStyle={styles.content}
          refreshControl={
            <RefreshControl
              refreshing={refreshing}
              onRefresh={() => void refresh()}
              tintColor={colors.accent}
            />
          }
        >
          {task.isError ? (
            <InlineError
              message={t("task.loadFailed", {
                msg: (task.error as Error).message,
              })}
              onRetry={() => void task.refetch()}
              retryLabel={t("retry")}
            />
          ) : null}
          <Card>
            <View style={styles.titleRow}>
              <Text style={[styles.title, { color: colors.ink }]}>
                {detail.title}
              </Text>
              <Badge
                label={t(stageKey(detail.stage))}
                tone={
                  stageTone(detail.stage) === "neutral"
                    ? "neutral"
                    : stageTone(detail.stage)
                }
              />
            </View>
            {detail.goal ? (
              <>
                <Text style={[styles.sectionLabel, { color: colors.inkSubtle }]}>
                  {t("task.goal")}
                </Text>
                <Text style={{ color: colors.inkMuted, fontSize: 13, lineHeight: 20 }}>
                  {detail.goal}
                </Text>
              </>
            ) : null}
            {detail.acceptance.length > 0 ? (
              <>
                <Text style={[styles.sectionLabel, { color: colors.inkSubtle }]}>
                  {t("task.acceptance")}
                </Text>
                {detail.acceptance.map((item, index) => (
                  <View key={index} style={styles.bulletRow}>
                    <View
                      style={[
                        styles.bulletDot,
                        { backgroundColor: colors.inkSubtle },
                      ]}
                    />
                    <Text
                      style={{
                        flex: 1,
                        color: colors.inkMuted,
                        fontSize: 12,
                        lineHeight: 18,
                      }}
                    >
                      {item}
                    </Text>
                  </View>
                ))}
              </>
            ) : null}
            {detail.deliverable_contract?.preset ? (
              <Text style={{ color: colors.inkSubtle, fontSize: 11 }}>
                {t("task.contract", {
                  preset: detail.deliverable_contract.preset,
                  version: detail.deliverable_contract.version ?? 1,
                })}
              </Text>
            ) : null}
          </Card>

          {pendingAttentions.length > 0 ? (
            <View style={{ gap: spacing.sm }}>
              <SectionHeader
                icon={<BellIcon size={15} color={colors.accent} />}
                title={t("inbox.pendingTitle")}
                count={pendingAttentions.length}
                style={{ marginTop: 0 }}
              />
              {respond.isError ? (
                <Text style={{ color: colors.danger, fontSize: 12 }}>
                  {t("inbox.actionFailed", {
                    msg: (respond.error as Error).message,
                  })}
                </Text>
              ) : null}
              {pendingAttentions.map((attention) => (
                <AttentionCard
                  key={attention.id}
                  attention={attention}
                  busy={respond.isPending}
                  onRespond={(body) =>
                    respond.mutate({ attentionId: attention.id, body })
                  }
                />
              ))}
            </View>
          ) : null}

          <Card>
            <View style={styles.titleRow}>
              <FileIcon size={16} color={colors.accentInk} />
              <Text style={[styles.cardTitle, { color: colors.ink }]}>
                {t("task.reportTitle")}
              </Text>
              {reportKey ? (
                <Badge label={t(reportKey)} />
              ) : null}
            </View>
            {detail.latest_report ? (
              <>
                <Text style={{ color: colors.inkMuted, fontSize: 13, lineHeight: 20 }}>
                  {detail.latest_report.summary || t("task.reportEmpty")}
                </Text>
                {detail.latest_report.next_action ? (
                  <Text style={{ color: colors.inkSubtle, fontSize: 12 }}>
                    {detail.latest_report.next_action}
                  </Text>
                ) : null}
              </>
            ) : (
              <Text style={{ color: colors.inkSubtle, fontSize: 12 }}>
                {t("task.noReport")}
              </Text>
            )}
          </Card>

          <Card>
            <View style={styles.titleRow}>
              <FileIcon size={16} color={colors.accentInk} />
              <Text style={[styles.cardTitle, { color: colors.ink }]}>
                {t("task.artifactsTitle")}
              </Text>
              {artifactItems.length > 0 ? (
                <Badge label={String(artifactItems.length)} />
              ) : null}
            </View>
            {artifacts.isLoading && !artifacts.data ? (
              <Text style={{ color: colors.inkSubtle, fontSize: 12 }}>
                {t("loading")}
              </Text>
            ) : null}
            {artifacts.isError && !artifacts.data ? (
              <InlineError
                message={t("task.artifactsLoadFailed", {
                  msg: (artifacts.error as Error).message,
                })}
                onRetry={() => void artifacts.refetch()}
                retryLabel={t("retry")}
              />
            ) : null}
            {artifacts.data && artifactItems.length === 0 ? (
              <Text style={{ color: colors.inkSubtle, fontSize: 12 }}>
                {t("task.artifactsEmpty")}
              </Text>
            ) : null}
            {artifactItems.map((artifact, index) => {
              const title = artifactTitle(artifact);
              return (
                <Pressable
                  key={artifact.id}
                  accessibilityRole={artifact.previewable ? "button" : undefined}
                  accessibilityLabel={title}
                  disabled={!artifact.previewable}
                  onPress={() => setViewingArtifact(artifact)}
                  style={[
                    styles.artifactRow,
                    index > 0 && { borderTopWidth: StyleSheet.hairlineWidth, borderTopColor: colors.line },
                  ]}
                >
                  <FileIcon size={14} color={colors.inkMuted} />
                  <View style={{ flex: 1, minWidth: 0 }}>
                    <Text
                      numberOfLines={1}
                      style={{ color: colors.ink, fontSize: 13, fontWeight: "600" }}
                    >
                      {title}
                    </Text>
                    <Text
                      numberOfLines={1}
                      style={{ color: colors.inkSubtle, fontSize: 11 }}
                    >
                      {artifact.path} · {formatArtifactSize(artifact.size)}
                    </Text>
                  </View>
                  <Text
                    style={{
                      color: artifact.previewable ? colors.accentInk : colors.inkSubtle,
                      fontSize: 11,
                      fontWeight: "600",
                    }}
                  >
                    {artifact.previewable
                      ? t("task.artifactPreview")
                      : t("task.artifactUnavailable")}
                  </Text>
                </Pressable>
              );
            })}
          </Card>

          {preflightFailed && detail.preflight ? (
            <Card
              style={{
                backgroundColor: colors.warningSoft,
                borderColor: colors.warning,
              }}
            >
              <View style={styles.titleRow}>
                <WarningIcon size={16} color={colors.warning} />
                <Text
                  style={{
                    color: colors.warning,
                    fontSize: 13,
                    fontWeight: "700",
                  }}
                >
                  {t("task.preflightFailedTitle")}
                </Text>
              </View>
              {detail.preflight.findings.map((item, index) => (
                <View key={`${item.code}-${index}`} style={styles.bulletRow}>
                  <View
                    style={[styles.bulletDot, { backgroundColor: colors.warning }]}
                  />
                  <Text
                    style={{
                      flex: 1,
                      color: colors.inkMuted,
                      fontSize: 12,
                      lineHeight: 18,
                    }}
                  >
                    {item.message}
                  </Text>
                </View>
              ))}
              {actions.includes("done") ? (
                <View style={{ gap: spacing.sm, marginTop: spacing.xs }}>
                  <TextInput
                    value={waiverReason}
                    onChangeText={setWaiverReason}
                    placeholder={t("task.waiverPlaceholder")}
                    placeholderTextColor={colors.inkSubtle}
                    aria-label={t("task.waiverPlaceholder")}
                    maxLength={500}
                    returnKeyType="done"
                    onSubmitEditing={submitWaiver}
                    style={[
                      styles.input,
                      {
                        color: colors.ink,
                        backgroundColor: colors.surface,
                        borderColor: colors.line,
                      },
                    ]}
                    editable={!control.isPending}
                  />
                  <AppButton
                    label={t("task.waiveAndDone")}
                    icon={<ShieldIcon size={15} color={colors.ink} />}
                    variant="outline"
                    loading={pendingAction === "done"}
                    onPress={submitWaiver}
                    disabled={control.isPending || !waiverReason.trim()}
                  />
                </View>
              ) : null}
            </Card>
          ) : null}

          {actions.length > 0 ? (
            <Card>
              <View style={styles.titleRow}>
                <SparkIcon size={16} color={colors.accentInk} />
                <Text style={[styles.cardTitle, { color: colors.ink }]}>
                  {t("task.actionsTitle")}
                </Text>
              </View>
              {control.isError ? (
                <Text style={{ color: colors.danger, fontSize: 12 }}>
                  {t("task.actionFailed", {
                    msg: (control.error as Error).message,
                  })}
                </Text>
              ) : null}
              <View style={styles.actionsRow}>
                {actions.map((action) => {
                  if (action === "steer") return null;
                  if (action === "done" && preflightFailed) return null;
                  const isStop = action === "stop";
                  return (
                    <AppButton
                      key={action}
                      label={controlLabel(action, t)}
                      icon={controlIcon(
                        action,
                        isStop ? colors.danger : colors.inkInverse,
                      )}
                      variant={isStop ? "danger" : "primary"}
                      loading={pendingAction === action}
                      disabled={control.isPending}
                      onPress={() => {
                        if (isStop) askStop();
                        else runControl({ action });
                      }}
                      style={{ flexGrow: 1, minWidth: 112 }}
                    />
                  );
                })}
              </View>
              {actions.includes("steer") ? (
                <View style={styles.steerRow}>
                  <TextInput
                    value={steerText}
                    onChangeText={setSteerText}
                    placeholder={t("task.steerPlaceholder")}
                    placeholderTextColor={colors.inkSubtle}
                    aria-label={t("task.steerPlaceholder")}
                    maxLength={2000}
                    returnKeyType="send"
                    onSubmitEditing={submitSteer}
                    style={[
                      styles.input,
                      {
                        flex: 1,
                        color: colors.ink,
                        backgroundColor: colors.surface,
                        borderColor: colors.line,
                      },
                    ]}
                    editable={!control.isPending}
                  />
                  <AppButton
                    label={t("task.sendSteer")}
                    icon={<SendIcon size={14} color={colors.ink} />}
                    variant="outline"
                    loading={pendingAction === "steer"}
                    onPress={submitSteer}
                    disabled={control.isPending || !steerText.trim()}
                  />
                </View>
              ) : null}
            </Card>
          ) : null}

          {detail.evidence.length > 0 ? (
            <View style={{ gap: spacing.sm }}>
              <SectionHeader
                icon={<ShieldIcon size={15} color={colors.accent} />}
                title={t("task.evidenceTitle")}
                count={detail.evidence.length}
                style={{ marginTop: 0 }}
              />
              {detail.evidence.map((item, index) => {
                const created = formatLocalTime(item.created_at);
                return (
                  <Card key={item.id || index}>
                    <View style={styles.titleRow}>
                      <Badge label={item.kind || "note"} />
                      {created ? (
                        <Text style={{ color: colors.inkSubtle, fontSize: 10 }}>
                          {created}
                        </Text>
                      ) : null}
                    </View>
                    {item.summary ? (
                      <Text
                        style={{
                          color: colors.inkMuted,
                          fontSize: 12,
                          lineHeight: 18,
                        }}
                      >
                        {item.summary}
                      </Text>
                    ) : null}
                  </Card>
                );
              })}
            </View>
          ) : null}

          {detail.events.length > 0 ? (
            <Card>
              <View style={styles.titleRow}>
                <ClockIcon size={16} color={colors.accentInk} />
                <Text style={[styles.cardTitle, { color: colors.ink }]}>
                  {t("task.eventsTitle")}
                </Text>
              </View>
              {detail.events
                .slice()
                .reverse()
                .map((event, index) => {
                  const created = formatLocalTime(event.created_at);
                  return (
                    <View
                      key={`${event.seq ?? index}-${event.type ?? ""}`}
                      style={styles.eventRow}
                    >
                      <View
                        style={[styles.bulletDot, { backgroundColor: colors.inkSubtle }]}
                      />
                      <Text
                        numberOfLines={1}
                        style={{ color: colors.inkMuted, fontSize: 11, flex: 1 }}
                      >
                        {event.type}
                      </Text>
                      {created ? (
                        <Text style={{ color: colors.inkSubtle, fontSize: 10 }}>
                          {created}
                        </Text>
                      ) : null}
                    </View>
                  );
                })}
            </Card>
          ) : null}
        </ScrollView>
      </KeyboardAvoidingView>
      <Modal
        visible={!!viewingArtifact}
        animationType="slide"
        onRequestClose={() => setViewingArtifact(null)}
      >
        <SafeAreaView
          style={[styles.viewerSafe, { backgroundColor: colors.canvas }]}
          edges={["top", "bottom"]}
        >
          <View style={[styles.viewerHeader, { borderBottomColor: colors.line }]}>
            <Text
              numberOfLines={2}
              style={{ flex: 1, color: colors.ink, fontSize: 15, fontWeight: "700" }}
            >
              {viewingArtifact ? artifactTitle(viewingArtifact) : ""}
            </Text>
            <AppButton
              label={t("close")}
              variant="outline"
              onPress={() => setViewingArtifact(null)}
            />
          </View>
          {artifactContent.isLoading ? (
            <Text style={{ color: colors.inkSubtle, padding: spacing.lg }}>
              {t("task.artifactLoading")}
            </Text>
          ) : null}
          {artifactContent.isError ? (
            <View style={{ padding: spacing.lg }}>
              <InlineError
                message={t("task.artifactLoadFailed", {
                  msg: (artifactContent.error as Error).message,
                })}
                onRetry={() => void artifactContent.refetch()}
                retryLabel={t("retry")}
              />
            </View>
          ) : null}
          {artifactContent.data ? (
            <ScrollView contentContainerStyle={{ padding: spacing.lg }}>
              {artifactContent.data.truncated ? (
                <Text
                  style={{
                    color: colors.warning,
                    fontSize: 11,
                    marginBottom: spacing.sm,
                  }}
                >
                  {t("task.artifactTruncated")}
                </Text>
              ) : null}
              {artifactContent.data.binary ? (
                <Text style={{ color: colors.inkMuted, fontSize: 13 }}>
                  {t("task.artifactBinary")}
                </Text>
              ) : (
                <Text
                  selectable
                  style={{
                    color: colors.ink,
                    fontSize: 12,
                    lineHeight: 18,
                    fontFamily: Platform.select({
                      ios: "Menlo",
                      android: "monospace",
                      default: "monospace",
                    }),
                  }}
                >
                  {artifactContent.data.content ?? ""}
                </Text>
              )}
            </ScrollView>
          ) : null}
        </SafeAreaView>
      </Modal>
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  safe: { flex: 1 },
  content: {
    padding: spacing.lg,
    paddingBottom: spacing.xl * 2,
    gap: spacing.md,
  },
  titleRow: {
    flexDirection: "row",
    alignItems: "center",
    gap: spacing.sm,
  },
  title: { flex: 1, fontSize: 18, fontWeight: "700" },
  cardTitle: { flex: 1, fontSize: 14, fontWeight: "700" },
  sectionLabel: {
    fontSize: 11,
    fontWeight: "600",
    textTransform: "uppercase",
    letterSpacing: 0.4,
  },
  bulletRow: {
    flexDirection: "row",
    alignItems: "flex-start",
    gap: spacing.sm,
    paddingTop: 3,
  },
  bulletDot: {
    width: 5,
    height: 5,
    borderRadius: 3,
    marginTop: 6,
  },
  input: {
    minHeight: 44,
    borderWidth: StyleSheet.hairlineWidth,
    borderRadius: radii.sm,
    paddingHorizontal: 12,
    fontSize: 13,
  },
  actionsRow: {
    flexDirection: "row",
    flexWrap: "wrap",
    gap: spacing.sm,
  },
  steerRow: {
    flexDirection: "row",
    alignItems: "center",
    gap: spacing.sm,
  },
  eventRow: {
    flexDirection: "row",
    alignItems: "center",
    gap: spacing.sm,
    paddingVertical: 4,
  },
  artifactRow: {
    flexDirection: "row",
    alignItems: "center",
    gap: spacing.sm,
    paddingVertical: 8,
  },
  viewerSafe: { flex: 1 },
  viewerHeader: {
    flexDirection: "row",
    alignItems: "center",
    gap: spacing.sm,
    paddingHorizontal: spacing.lg,
    paddingVertical: spacing.sm,
    borderBottomWidth: StyleSheet.hairlineWidth,
  },
});
