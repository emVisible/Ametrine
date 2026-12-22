import { useLocalSearchParams, useRouter } from "expo-router";
import { useState } from "react";
import {
  RefreshControl,
  ScrollView,
  StyleSheet,
  Text,
  View,
} from "react-native";
import { SafeAreaView } from "react-native-safe-area-context";
import { AttentionCard } from "../../src/components/AttentionCard";
import { ConnectionBadge } from "../../src/components/ConnectionBadge";
import {
  BellIcon,
  CheckCircleIcon,
  RefreshIcon,
  TasksIcon,
} from "../../src/components/icons";
import { PushBanner } from "../../src/components/PushBanner";
import { TaskRow } from "../../src/components/TaskRow";
import {
  EmptyState,
  ErrorBox,
  IconButton,
  InlineError,
  SectionHeader,
  SkeletonCard,
} from "../../src/components/ui";
import {
  useInboxQuery,
  useMeQuery,
  useRespondAttention,
} from "../../src/hooks/queries";
import { useI18n } from "../../src/i18n";
import { spacing, useThemeColors } from "../../src/theme";

export default function InboxScreen() {
  const { t } = useI18n();
  const colors = useThemeColors();
  const router = useRouter();
  const params = useLocalSearchParams<{ attention?: string }>();
  const highlightedId = typeof params.attention === "string" ? params.attention : null;
  const inbox = useInboxQuery();
  const me = useMeQuery();
  const respond = useRespondAttention();
  const [refreshing, setRefreshing] = useState(false);

  const refresh = async () => {
    setRefreshing(true);
    try {
      await Promise.all([inbox.refetch(), me.refetch()]);
    } finally {
      setRefreshing(false);
    }
  };

  const data = inbox.data;

  return (
    <SafeAreaView
      style={[styles.safe, { backgroundColor: colors.canvas }]}
      edges={["top"]}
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
        <View style={styles.header}>
          <View style={styles.headerRow}>
            <Text style={[styles.title, { color: colors.ink }]}>
              {t("inbox.title")}
            </Text>
            <IconButton
              accessibilityLabel={t("refresh")}
              icon={<RefreshIcon size={18} color={colors.inkMuted} />}
              loading={refreshing}
              onPress={() => void refresh()}
            />
          </View>
          <Text style={[styles.subtitle, { color: colors.inkSubtle }]}>
            {me.data?.user?.name
              ? t("inbox.greeting", { name: me.data.user.name })
              : t("inbox.subtitle")}
          </Text>
          <View style={{ marginTop: spacing.sm }}>
            <ConnectionBadge />
          </View>
        </View>

        <PushBanner />

        {inbox.isLoading && !data ? (
          <View style={styles.list}>
            <SkeletonCard lines={2} />
            <SkeletonCard lines={2} />
          </View>
        ) : null}
        {inbox.isError && !data ? (
          <ErrorBox
            message={t("inbox.loadFailed", {
              msg: (inbox.error as Error).message,
            })}
            onRetry={() => void inbox.refetch()}
            retryLabel={t("retry")}
          />
        ) : null}
        {inbox.isError && data ? (
          <InlineError
            message={t("inbox.loadFailed", {
              msg: (inbox.error as Error).message,
            })}
            onRetry={() => void inbox.refetch()}
            retryLabel={t("retry")}
          />
        ) : null}

        {data ? (
          <>
            <SectionHeader
              icon={<BellIcon size={15} color={colors.accent} />}
              title={t("inbox.pendingTitle")}
              count={data.attentions.length}
            />
            {respond.isError ? (
              <Text style={{ color: colors.danger, fontSize: 12 }}>
                {t("inbox.actionFailed", {
                  msg: (respond.error as Error).message,
                })}
              </Text>
            ) : null}
            {data.attentions.length === 0 ? (
              <EmptyState
                icon={<CheckCircleIcon size={22} color={colors.success} />}
                title={t("inbox.pendingEmpty")}
              />
            ) : (
              <View style={styles.list}>
                {data.attentions.map((attention) => (
                  <AttentionCard
                    key={attention.id}
                    attention={attention}
                    busy={respond.isPending}
                    highlighted={attention.id === highlightedId}
                    onRespond={(body) =>
                      respond.mutate({ attentionId: attention.id, body })
                    }
                  />
                ))}
              </View>
            )}

            <SectionHeader
              icon={<TasksIcon size={15} color={colors.accent} />}
              title={t("inbox.tasksTitle")}
              count={data.tasks.length}
            />
            {data.tasks.length === 0 ? (
              <EmptyState
                icon={<TasksIcon size={22} color={colors.inkSubtle} />}
                title={t("inbox.tasksEmpty")}
              />
            ) : (
              <View style={styles.list}>
                {data.tasks.map((task) => (
                  <TaskRow
                    key={task.id}
                    task={task}
                    highlighted={
                      !!highlightedId && task.pending_attention?.id === highlightedId
                    }
                    onPress={() => router.push(`/task/${task.id}`)}
                  />
                ))}
              </View>
            )}
          </>
        ) : null}
      </ScrollView>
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
  header: { gap: 4 },
  headerRow: {
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "space-between",
  },
  title: { fontSize: 28, fontWeight: "700" },
  subtitle: { fontSize: 13 },
  list: { gap: spacing.sm },
});
