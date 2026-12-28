import { useLocalSearchParams, useRouter } from "expo-router";
import { useState } from "react";
import {
  Pressable,
  RefreshControl,
  ScrollView,
  StyleSheet,
  Text,
  TextInput,
  View,
} from "react-native";
import { SafeAreaView } from "react-native-safe-area-context";
import {
  AppButton,
  Badge,
  Card,
  ErrorBox,
  InlineError,
  SectionHeader,
  SkeletonCard,
} from "../../src/components/ui";
import type { MobileProjectEntry } from "../../src/api/contracts";
import { formatLocalTime } from "../../src/helpers/pairing";
import {
  useProjectCheckpointsQuery,
  useProjectQuery,
  useSendProjectMessage,
} from "../../src/hooks/queries";
import { useI18n } from "../../src/i18n";
import { radii, spacing, useThemeColors } from "../../src/theme";

function EntryList({
  title,
  items,
}: {
  title: string;
  items: MobileProjectEntry[];
}) {
  const colors = useThemeColors();
  if (!items.length) return null;
  return (
    <View style={{ gap: spacing.xs }}>
      <Text style={{ color: colors.inkMuted, fontSize: 11, fontWeight: "600" }}>
        {title}
      </Text>
      {items.map((item, index) => (
        <View
          key={`${item.log_id ?? "e"}-${index}`}
          style={[
            styles.entry,
            { backgroundColor: colors.surfaceSunken, borderColor: colors.line },
          ]}
        >
          <Text style={{ color: colors.ink, fontSize: 12, lineHeight: 17 }}>
            {item.text}
          </Text>
        </View>
      ))}
    </View>
  );
}

export default function ProjectScreen() {
  const { t } = useI18n();
  const colors = useThemeColors();
  const router = useRouter();
  const params = useLocalSearchParams<{ id?: string | string[] }>();
  const projectId = typeof params.id === "string" ? params.id : undefined;
  const project = useProjectQuery(projectId);
  const sendMessage = useSendProjectMessage(projectId);
  const [selectedSessionId, setSelectedSessionId] = useState<string | undefined>();
  const [message, setMessage] = useState("");
  const [sent, setSent] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const detail = project.data;
  const primaryId = detail?.primary_session?.id;
  const activeSessionId =
    selectedSessionId ||
    primaryId ||
    detail?.sessions[0]?.id ||
    undefined;
  const checkpoints = useProjectCheckpointsQuery(projectId, activeSessionId);

  const refresh = async () => {
    setRefreshing(true);
    try {
      await project.refetch();
      if (activeSessionId) await checkpoints.refetch();
    } finally {
      setRefreshing(false);
    }
  };
  const submitMessage = () => {
    const text = message.trim();
    if (!text || sendMessage.isPending) return;
    setSent(false);
    sendMessage.mutate(
      { text },
      {
        onSuccess: () => {
          setMessage("");
          setSent(true);
        },
      },
    );
  };
  const syncPending = detail
    ? detail.sync.pending_jobs + detail.sync.running_jobs
    : 0;

  if (project.isError && !detail) {
    return (
      <SafeAreaView
        style={[styles.safe, { backgroundColor: colors.canvas }]}
        edges={["bottom"]}
      >
        <View style={styles.pad}>
          <ErrorBox
            message={t("project.loadFailed", {
              msg: (project.error as Error).message,
            })}
            onRetry={() => void project.refetch()}
            retryLabel={t("retry")}
          />
        </View>
      </SafeAreaView>
    );
  }
  if (!detail) {
    return (
      <SafeAreaView
        style={[styles.safe, { backgroundColor: colors.canvas }]}
        edges={["bottom"]}
      >
        <View style={styles.pad}>
          <SkeletonCard lines={3} />
          <SkeletonCard lines={4} />
        </View>
      </SafeAreaView>
    );
  }
  const state = detail.state;
  const hasState =
    !!state.focus ||
    !!state.brief ||
    state.decisions.length +
      state.constraints.length +
      state.open_loops.length +
      state.next_steps.length > 0;
  return (
    <SafeAreaView
      style={[styles.safe, { backgroundColor: colors.canvas }]}
      edges={["bottom"]}
    >
      <ScrollView
        contentContainerStyle={[styles.content, { paddingBottom: spacing.xl * 2 }]}
        refreshControl={
          <RefreshControl
            refreshing={refreshing}
            onRefresh={() => void refresh()}
            tintColor={colors.accent}
          />
        }
      >
        <Card style={{ gap: spacing.sm }}>
          <Text style={[styles.title, { color: colors.ink }]}>
            {detail.project.name}
          </Text>
          <Text style={{ color: colors.inkMuted, fontSize: 12, lineHeight: 18 }}>
            {state.focus || t("projects.focusEmpty")}
          </Text>
          {state.brief ? (
            <Text style={{ color: colors.inkSubtle, fontSize: 11, lineHeight: 16 }}>
              {state.brief}
            </Text>
          ) : null}
          <View style={styles.syncRow}>
            <Badge
              label={
                syncPending > 0
                  ? t("project.syncPending", { n: syncPending })
                  : t("project.sync")
              }
              tone={syncPending > 0 ? "warning" : "neutral"}
            />
            {detail.sync.last_synced_at ? (
              <Text style={{ color: colors.inkSubtle, fontSize: 10 }}>
                {formatLocalTime(detail.sync.last_synced_at)}
              </Text>
            ) : null}
          </View>
        </Card>

        <Card style={{ gap: spacing.sm }}>
          <Text style={{ color: colors.ink, fontSize: 13, fontWeight: "600" }}>
            {t("project.messageLabel")}
          </Text>
          <TextInput
            accessibilityLabel={t("project.messagePlaceholder")}
            value={message}
            onChangeText={(value) => {
              setMessage(value);
              setSent(false);
            }}
            placeholder={t("project.messagePlaceholder")}
            placeholderTextColor={colors.inkSubtle}
            multiline
            editable={!sendMessage.isPending}
            style={[
              styles.input,
              {
                color: colors.ink,
                borderColor: colors.line,
                backgroundColor: colors.surfaceSunken,
              },
            ]}
          />
          <View style={styles.sendRow}>
            {sent ? (
              <Text style={{ color: colors.success, fontSize: 11, flex: 1 }}>
                {t("project.sent")}
              </Text>
            ) : (
              <View style={{ flex: 1 }} />
            )}
            <AppButton
              label={
                sendMessage.isPending
                  ? t("project.sending")
                  : t("project.send")
              }
              loading={sendMessage.isPending}
              disabled={!message.trim()}
              onPress={submitMessage}
            />
          </View>
          {sendMessage.isError ? (
            <InlineError
              message={t("project.sendFailed", {
                msg: (sendMessage.error as Error).message,
              })}
            />
          ) : null}
        </Card>

        <SectionHeader title={t("projects.nextSteps")} count={state.next_steps.length} />
        {hasState ? (
          <Card style={{ gap: spacing.sm }}>
            <EntryList title={t("project.nextSteps")} items={state.next_steps} />
            <EntryList title={t("project.openLoops")} items={state.open_loops} />
            <EntryList title={t("project.decisions")} items={state.decisions} />
            <EntryList title={t("project.constraints")} items={state.constraints} />
          </Card>
        ) : (
          <Card>
            <Text style={{ color: colors.inkSubtle, fontSize: 12 }}>
              {t("project.stateEmpty")}
            </Text>
          </Card>
        )}

        <SectionHeader title={t("project.sessions")} count={detail.sessions.length} />
        {detail.sessions.length === 0 ? (
          <Card>
            <Text style={{ color: colors.inkSubtle, fontSize: 12 }}>
              {t("project.checkpointsEmpty")}
            </Text>
          </Card>
        ) : (
          <View style={{ gap: spacing.xs }}>
            {detail.sessions.map((session) => {
              const active = session.id === activeSessionId;
              const primary = session.id === primaryId;
              return (
                <Pressable
                  key={session.id}
                  accessibilityRole="button"
                  accessibilityState={{ selected: active }}
                  onPress={() => setSelectedSessionId(session.id)}
                  style={[
                    styles.sessionCard,
                    {
                      backgroundColor: active ? colors.accentSoft : colors.surface,
                      borderColor: active ? colors.accent : colors.line,
                    },
                  ]}
                >
                  <View style={styles.sessionHeader}>
                    <Text
                      style={{
                        color: colors.ink,
                        fontSize: 12,
                        fontWeight: "600",
                        flex: 1,
                      }}
                      numberOfLines={1}
                    >
                      {session.title || session.id}
                    </Text>
                    {primary ? (
                      <Badge label={t("project.primarySession")} tone="accent" />
                    ) : null}
                  </View>
                  {session.latest_checkpoint ? (
                    <Text
                      style={{
                        color: colors.inkMuted,
                        fontSize: 11,
                        lineHeight: 16,
                      }}
                      numberOfLines={2}
                    >
                      {session.latest_checkpoint.summary}
                    </Text>
                  ) : null}
                </Pressable>
              );
            })}
          </View>
        )}

        <SectionHeader
          title={t("project.checkpoints")}
          count={checkpoints.data?.items.length ?? 0}
        />
        {checkpoints.isLoading ? (
          <SkeletonCard lines={2} />
        ) : checkpoints.isError ? (
          <InlineError
            message={(checkpoints.error as Error).message}
            onRetry={() => void checkpoints.refetch()}
            retryLabel={t("retry")}
          />
        ) : (checkpoints.data?.items.length ?? 0) === 0 ? (
          <Card>
            <Text style={{ color: colors.inkSubtle, fontSize: 12 }}>
              {t("project.checkpointsEmpty")}
            </Text>
          </Card>
        ) : (
          <Card style={{ gap: spacing.sm }}>
            {(checkpoints.data?.items ?? []).map((item) => (
              <View
                key={item.id}
                style={[
                  styles.entry,
                  { backgroundColor: colors.surfaceSunken, borderColor: colors.line },
                ]}
              >
                <Text style={{ color: colors.ink, fontSize: 12, lineHeight: 17 }}>
                  {item.summary}
                </Text>
                {item.changed_files?.length ? (
                  <Text style={{ color: colors.inkSubtle, fontSize: 10 }}>
                    {item.changed_files.join(" · ")}
                  </Text>
                ) : null}
              </View>
            ))}
          </Card>
        )}

        <SectionHeader title={t("project.tasks")} count={detail.tasks.length} />
        {detail.tasks.length === 0 ? (
          <Card>
            <Text style={{ color: colors.inkSubtle, fontSize: 12 }}>
              {t("project.tasksEmpty")}
            </Text>
          </Card>
        ) : (
          <View style={{ gap: spacing.xs }}>
            {detail.tasks.map((task) => (
              <Pressable
                key={task.id}
                accessibilityRole="button"
                onPress={() => router.push(`/task/${task.id}`)}
                style={[
                  styles.sessionCard,
                  { backgroundColor: colors.surface, borderColor: colors.line },
                ]}
              >
                <View style={styles.sessionHeader}>
                  <Text
                    style={{
                      color: colors.ink,
                      fontSize: 12,
                      fontWeight: "600",
                      flex: 1,
                    }}
                    numberOfLines={1}
                  >
                    {task.title}
                  </Text>
                  <Badge label={task.stage} />
                </View>
                {task.latest_report?.summary ? (
                  <Text
                    style={{ color: colors.inkMuted, fontSize: 11 }}
                    numberOfLines={2}
                  >
                    {task.latest_report.summary}
                  </Text>
                ) : null}
              </Pressable>
            ))}
          </View>
        )}

        <SectionHeader title={t("project.reviews")} count={detail.reviews.length} />
        {detail.reviews.length === 0 ? (
          <Card>
            <Text style={{ color: colors.inkSubtle, fontSize: 12 }}>
              {t("project.reviewsEmpty")}
            </Text>
          </Card>
        ) : (
          <Card style={{ gap: spacing.sm }}>
            {detail.reviews.map((review) => (
              <View
                key={review.id}
                style={[
                  styles.entry,
                  { backgroundColor: colors.surfaceSunken, borderColor: colors.line },
                ]}
              >
                <Text style={{ color: colors.inkMuted, fontSize: 12, lineHeight: 17 }}>
                  {review.summary}
                </Text>
              </View>
            ))}
          </Card>
        )}
      </ScrollView>
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  safe: { flex: 1 },
  pad: { padding: spacing.lg, gap: spacing.md },
  content: { padding: spacing.lg, gap: spacing.md },
  title: { fontSize: 24, fontWeight: "700" },
  syncRow: { flexDirection: "row", alignItems: "center", gap: spacing.sm },
  input: {
    minHeight: 76,
    borderWidth: StyleSheet.hairlineWidth,
    borderRadius: radii.md,
    paddingHorizontal: spacing.sm,
    paddingVertical: spacing.sm,
    fontSize: 13,
    textAlignVertical: "top",
  },
  sendRow: { flexDirection: "row", alignItems: "center", gap: spacing.sm },
  entry: {
    borderWidth: StyleSheet.hairlineWidth,
    borderRadius: radii.md,
    paddingHorizontal: spacing.sm,
    paddingVertical: spacing.sm,
    gap: 4,
  },
  sessionCard: {
    borderWidth: StyleSheet.hairlineWidth,
    borderRadius: radii.lg,
    paddingHorizontal: spacing.md,
    paddingVertical: spacing.sm,
    gap: 4,
  },
  sessionHeader: { flexDirection: "row", alignItems: "center", gap: spacing.sm },
});
