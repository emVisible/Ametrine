import { Redirect, useLocalSearchParams } from "expo-router";
import { useState } from "react";
import {
  Alert,
  KeyboardAvoidingView,
  Platform,
  ScrollView,
  StyleSheet,
  Text,
  TextInput,
  View,
} from "react-native";
import { SafeAreaView } from "react-native-safe-area-context";
import { AttentionCard } from "../../src/components/AttentionCard";
import {
  AppButton,
  Badge,
  Card,
  ErrorBox,
  LoadingView,
} from "../../src/components/ui";
import { AmyApiError } from "../../src/api/client";
import {
  isControlAction,
  reportStateKey,
  stageKey,
  stageTone,
} from "../../src/helpers/pairing";
import type { MobileControlBody } from "../../src/api/contracts";
import {
  useControlTask,
  useRespondAttention,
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

export default function TaskDetailScreen() {
  const { t } = useI18n();
  const colors = useThemeColors();
  const params = useLocalSearchParams<{ id?: string }>();
  const taskId = typeof params.id === "string" ? params.id : undefined;
  const token = useSession((state) => state.token);
  const task = useTaskQuery(taskId);
  const control = useControlTask();
  const respond = useRespondAttention();
  const [steerText, setSteerText] = useState("");
  const [waiverReason, setWaiverReason] = useState("");

  if (!token) return <Redirect href="/pair" />;

  const detail = task.data;
  const notFound =
    task.error instanceof AmyApiError && task.error.status === 404;

  const runControl = (body: MobileControlBody) => {
    if (!taskId) return;
    control.mutate({ taskId, body });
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
    runControl({ action: "steer", text });
  };

  const submitWaiver = () => {
    const reason = waiverReason.trim();
    if (!reason || control.isPending) return;
    runControl({
      action: "done",
      meta: { preflight_override_reason: reason },
    });
  };

  if (task.isLoading && !detail) {
    return (
      <SafeAreaView
        style={[styles.safe, { backgroundColor: colors.canvas }]}
        edges={["bottom"]}
      >
        <LoadingView label={t("loading")} />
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

  return (
    <SafeAreaView
      style={[styles.safe, { backgroundColor: colors.canvas }]}
      edges={["bottom"]}
    >
      <KeyboardAvoidingView
        style={{ flex: 1 }}
        behavior={Platform.OS === "ios" ? "padding" : undefined}
      >
        <ScrollView contentContainerStyle={styles.content}>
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
                  <Text
                    key={index}
                    style={{ color: colors.inkMuted, fontSize: 12, lineHeight: 18 }}
                  >
                    · {item}
                  </Text>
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
              <Text style={[styles.sectionTitle, { color: colors.ink }]}>
                {t("inbox.pendingTitle")}
              </Text>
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

          {preflightFailed && detail.preflight ? (
            <Card
              style={{
                backgroundColor: colors.warningSoft,
                borderColor: colors.warning,
              }}
            >
              <Text
                style={{
                  color: colors.warning,
                  fontSize: 13,
                  fontWeight: "700",
                }}
              >
                {t("task.preflightFailedTitle")}
              </Text>
              {detail.preflight.findings.map((item, index) => (
                <Text
                  key={`${item.code}-${index}`}
                  style={{ color: colors.inkMuted, fontSize: 12, lineHeight: 18 }}
                >
                  · {item.message}
                </Text>
              ))}
              {actions.includes("done") ? (
                <View style={{ gap: spacing.sm, marginTop: spacing.xs }}>
                  <TextInput
                    value={waiverReason}
                    onChangeText={setWaiverReason}
                    placeholder={t("task.waiverPlaceholder")}
                    placeholderTextColor={colors.inkSubtle}
                    aria-label={t("task.waiverPlaceholder")}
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
                    label={
                      control.isPending
                        ? t("settings.working")
                        : t("task.waiveAndDone")
                    }
                    variant="outline"
                    onPress={submitWaiver}
                    disabled={control.isPending || !waiverReason.trim()}
                  />
                </View>
              ) : null}
            </Card>
          ) : null}

          {actions.length > 0 ? (
            <Card>
              <Text style={[styles.cardTitle, { color: colors.ink }]}>
                {t("task.actionsTitle")}
              </Text>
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
                  return (
                    <AppButton
                      key={action}
                      label={controlLabel(action, t)}
                      variant={action === "stop" ? "outline" : "primary"}
                      disabled={control.isPending}
                      onPress={() => {
                        if (action === "stop") askStop();
                        else runControl({ action });
                      }}
                      style={
                        action === "stop"
                          ? { flexGrow: 1 }
                          : { flexGrow: 1 }
                      }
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
                    variant="outline"
                    onPress={submitSteer}
                    disabled={control.isPending || !steerText.trim()}
                  />
                </View>
              ) : null}
            </Card>
          ) : null}

          {detail.evidence.length > 0 ? (
            <View style={{ gap: spacing.sm }}>
              <Text style={[styles.sectionTitle, { color: colors.ink }]}>
                {t("task.evidenceTitle")}
              </Text>
              {detail.evidence.map((item, index) => (
                <Card key={item.id || index}>
                  <View style={styles.titleRow}>
                    <Badge label={item.kind || "note"} />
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
              ))}
            </View>
          ) : null}

          {detail.events.length > 0 ? (
            <Card>
              <Text style={[styles.cardTitle, { color: colors.ink }]}>
                {t("task.eventsTitle")}
              </Text>
              {detail.events
                .slice()
                .reverse()
                .map((event, index) => (
                  <View key={`${event.seq ?? index}-${event.type ?? ""}`} style={styles.eventRow}>
                    <Text
                      numberOfLines={1}
                      style={{ color: colors.inkMuted, fontSize: 11, flex: 1 }}
                    >
                      {event.type}
                    </Text>
                  </View>
                ))}
            </Card>
          ) : null}
        </ScrollView>
      </KeyboardAvoidingView>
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
  sectionTitle: { fontSize: 15, fontWeight: "700" },
  sectionLabel: {
    fontSize: 11,
    fontWeight: "600",
    textTransform: "uppercase",
    letterSpacing: 0.4,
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
    paddingVertical: 4,
  },
});
