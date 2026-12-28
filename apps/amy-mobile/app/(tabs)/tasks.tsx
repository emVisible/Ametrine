import { useRouter } from "expo-router";
import { useState } from "react";
import {
  Pressable,
  RefreshControl,
  ScrollView,
  StyleSheet,
  Text,
  View,
} from "react-native";
import { SafeAreaView } from "react-native-safe-area-context";
import { DispatchSheet } from "../../src/components/DispatchSheet";
import { PlusIcon, RefreshIcon, TasksIcon } from "../../src/components/icons";
import { TaskRow } from "../../src/components/TaskRow";
import {
  AppButton,
  EmptyState,
  ErrorBox,
  IconButton,
  InlineError,
  SkeletonCard,
} from "../../src/components/ui";
import { useProjectsQuery, useTasksQuery } from "../../src/hooks/queries";
import { useI18n } from "../../src/i18n";
import { radii, spacing, useThemeColors } from "../../src/theme";

export default function TasksScreen() {
  const { t } = useI18n();
  const colors = useThemeColors();
  const router = useRouter();
  const tasks = useTasksQuery();
  const projects = useProjectsQuery();
  const [refreshing, setRefreshing] = useState(false);
  const [dispatching, setDispatching] = useState(false);
  const items = tasks.data?.items ?? [];

  const refresh = async () => {
    setRefreshing(true);
    try {
      await Promise.all([tasks.refetch(), projects.refetch()]);
    } finally {
      setRefreshing(false);
    }
  };
  const projectItems = projects.data?.items ?? [];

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
            <View
              style={[
                styles.countPill,
                {
                  backgroundColor: colors.surfaceSunken,
                  borderColor: colors.line,
                },
              ]}
            >
              <Text style={{ color: colors.inkSubtle, fontSize: 11, fontWeight: "600" }}>
                {tasks.data.total}
              </Text>
            </View>
          ) : null}
          <View style={{ flex: 1 }} />
          <AppButton
            label={t("dispatch.entry")}
            icon={<PlusIcon size={15} color={colors.inkInverse} />}
            onPress={() => setDispatching(true)}
            style={styles.dispatchButton}
          />
          <IconButton
            accessibilityLabel={t("refresh")}
            icon={<RefreshIcon size={18} color={colors.inkMuted} />}
            loading={refreshing}
            onPress={() => void refresh()}
          />
        </View>
        <View style={styles.projectsBlock}>
          <View style={styles.sectionHeaderRow}>
            <Text style={[styles.sectionTitle, { color: colors.ink }]}>
              {t("projects.title")}
            </Text>
            {projects.data ? (
              <Text style={{ color: colors.inkSubtle, fontSize: 11 }}>
                {projects.data.total}
              </Text>
            ) : null}
          </View>
          {projects.isLoading && !projects.data ? (
            <SkeletonCard lines={2} />
          ) : projects.isError && !projects.data ? (
            <ErrorBox
              message={t("projects.loadFailed", {
                msg: (projects.error as Error).message,
              })}
              onRetry={() => void projects.refetch()}
              retryLabel={t("retry")}
            />
          ) : projectItems.length === 0 ? (
            <Text style={{ color: colors.inkSubtle, fontSize: 12 }}>
              {t("projects.empty")}
            </Text>
          ) : (
            <View style={styles.list}>
              {projectItems.map((project) => (
                <Pressable
                  key={project.id}
                  accessibilityRole="button"
                  accessibilityLabel={`${t("projects.open")} ${project.name}`}
                  onPress={() => router.push(`/project/${project.id}`)}
                  style={[
                    styles.projectCard,
                    {
                      backgroundColor: colors.surface,
                      borderColor: colors.line,
                    },
                  ]}
                >
                  <Text
                    style={{ color: colors.ink, fontSize: 14, fontWeight: "600" }}
                    numberOfLines={1}
                  >
                    {project.name}
                  </Text>
                  <Text
                    style={{ color: colors.inkMuted, fontSize: 12 }}
                    numberOfLines={2}
                  >
                    {project.focus || t("projects.focusEmpty")}
                  </Text>
                  {project.next_steps.length > 0 ? (
                    <Text
                      style={{ color: colors.inkSubtle, fontSize: 11 }}
                      numberOfLines={1}
                    >
                      {t("projects.nextSteps")}: {project.next_steps[project.next_steps.length - 1]?.text}
                    </Text>
                  ) : null}
                  {project.primary_session ? (
                    <Text
                      style={{ color: colors.inkSubtle, fontSize: 10 }}
                      numberOfLines={1}
                    >
                      {t("projects.primarySession")}: {project.primary_session.title}
                    </Text>
                  ) : null}
                </Pressable>
              ))}
            </View>
          )}
        </View>
        {tasks.isLoading && !tasks.data ? (
          <View style={styles.list}>
            <SkeletonCard lines={2} />
            <SkeletonCard lines={2} />
            <SkeletonCard lines={2} />
          </View>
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
        {tasks.isError && tasks.data ? (
          <InlineError
            message={t("tasks.loadFailed", {
              msg: (tasks.error as Error).message,
            })}
            onRetry={() => void tasks.refetch()}
            retryLabel={t("retry")}
          />
        ) : null}
        {tasks.data && items.length === 0 ? (
          <EmptyState
            icon={<TasksIcon size={22} color={colors.inkSubtle} />}
            title={t("tasks.empty")}
          />
        ) : null}
        {tasks.data && items.length > 0 ? (
          <View style={styles.list}>
            {items.map((task) => (
              <TaskRow
                key={task.id}
                task={task}
                onPress={() => router.push(`/task/${task.id}`)}
              />
            ))}
          </View>
        ) : null}
      </ScrollView>
      {dispatching ? (
        <DispatchSheet
          onClose={() => setDispatching(false)}
          onDispatched={(task) => {
            setDispatching(false);
            router.push(`/task/${task.id}`);
          }}
        />
      ) : null}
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
    alignItems: "center",
    gap: spacing.sm,
  },
  title: { fontSize: 28, fontWeight: "700" },
  countPill: {
    borderRadius: radii.pill,
    borderWidth: StyleSheet.hairlineWidth,
    paddingHorizontal: 8,
    paddingVertical: 2,
  },
  list: { gap: spacing.sm },
  projectsBlock: { gap: spacing.xs },
  sectionHeaderRow: { flexDirection: "row", alignItems: "baseline", gap: spacing.sm },
  sectionTitle: { fontSize: 16, fontWeight: "700" },
  projectCard: {
    borderWidth: StyleSheet.hairlineWidth,
    borderRadius: radii.lg,
    paddingHorizontal: spacing.md,
    paddingVertical: spacing.sm,
    gap: 4,
  },
  dispatchButton: {
    paddingHorizontal: 10,
  },
});
