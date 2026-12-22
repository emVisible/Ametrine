import { useRouter } from "expo-router";
import { useState } from "react";
import {
  RefreshControl,
  ScrollView,
  StyleSheet,
  Text,
  View,
} from "react-native";
import { SafeAreaView } from "react-native-safe-area-context";
import { TaskRow } from "../../src/components/TaskRow";
import { EmptyText, ErrorBox, LoadingView } from "../../src/components/ui";
import { useTasksQuery } from "../../src/hooks/queries";
import { useI18n } from "../../src/i18n";
import { spacing, useThemeColors } from "../../src/theme";

export default function TasksScreen() {
  const { t } = useI18n();
  const colors = useThemeColors();
  const router = useRouter();
  const tasks = useTasksQuery();
  const [refreshing, setRefreshing] = useState(false);
  const items = tasks.data?.items ?? [];

  const refresh = async () => {
    setRefreshing(true);
    try {
      await tasks.refetch();
    } finally {
      setRefreshing(false);
    }
  };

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
            {t("tasks.title")}
          </Text>
          {tasks.data ? (
            <Text style={{ color: colors.inkSubtle, fontSize: 12 }}>
              {tasks.data.total}
            </Text>
          ) : null}
        </View>
        {tasks.isLoading && !tasks.data ? (
          <LoadingView label={t("loading")} />
        ) : null}
        {tasks.isError && !tasks.data ? (
          <ErrorBox
            message={t("tasks.loadFailed", {
              msg: (tasks.error as Error).message,
            })}
            onRetry={() => void tasks.refetch()}
            retryLabel={t("retry")}
          />
        ) : null}
        {tasks.data && items.length === 0 ? (
          <EmptyText>{t("tasks.empty")}</EmptyText>
        ) : (
          <View style={styles.list}>
            {items.map((task) => (
              <TaskRow
                key={task.id}
                task={task}
                onPress={() => router.push(`/task/${task.id}`)}
              />
            ))}
          </View>
        )}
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
  header: {
    flexDirection: "row",
    alignItems: "baseline",
    gap: spacing.sm,
  },
  title: { fontSize: 28, fontWeight: "700" },
  list: { gap: spacing.sm },
});
