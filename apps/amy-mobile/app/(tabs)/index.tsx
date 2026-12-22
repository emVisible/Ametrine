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
import { PushBanner } from "../../src/components/PushBanner";
import { TaskRow } from "../../src/components/TaskRow";
import { EmptyText, ErrorBox, LoadingView } from "../../src/components/ui";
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
          <Text style={[styles.title, { color: colors.ink }]}>
            {t("inbox.title")}
          </Text>
          <Text style={[styles.subtitle, { color: colors.inkSubtle }]}>
            {me.data?.user?.name
              ? t("inbox.greeting", { name: me.data.user.name })
              : t("inbox.subtitle")}
          </Text>
        </View>

        <PushBanner />

        {inbox.isLoading && !data ? (
          <LoadingView label={t("loading")} />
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

        {data ? (
          <>
            <View style={styles.sectionHeader}>
              <Text style={[styles.sectionTitle, { color: colors.ink }]}>
                {t("inbox.pendingTitle")}
              </Text>
              <Text style={[styles.count, { color: colors.inkSubtle }]}>
                {data.attentions.length}
              </Text>
            </View>
            {respond.isError ? (
              <Text style={{ color: colors.danger, fontSize: 12 }}>
                {t("inbox.actionFailed", {
                  msg: (respond.error as Error).message,
                })}
              </Text>
            ) : null}
            {data.attentions.length === 0 ? (
              <EmptyText>{t("inbox.pendingEmpty")}</EmptyText>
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

            <View style={styles.sectionHeader}>
              <Text style={[styles.sectionTitle, { color: colors.ink }]}>
                {t("inbox.tasksTitle")}
              </Text>
              <Text style={[styles.count, { color: colors.inkSubtle }]}>
                {data.tasks.length}
              </Text>
            </View>
            {data.tasks.length === 0 ? (
              <EmptyText>{t("inbox.tasksEmpty")}</EmptyText>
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
  title: { fontSize: 28, fontWeight: "700" },
  subtitle: { fontSize: 13 },
  sectionHeader: {
    flexDirection: "row",
    alignItems: "baseline",
    gap: spacing.sm,
    marginTop: spacing.xs,
  },
  sectionTitle: { fontSize: 16, fontWeight: "700" },
  count: { fontSize: 12 },
  list: { gap: spacing.sm },
});
