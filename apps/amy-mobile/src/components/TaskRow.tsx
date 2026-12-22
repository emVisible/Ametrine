import { Pressable, StyleSheet, Text, View } from "react-native";
import type { MobileTaskSummary } from "../api/contracts";
import { reportStateKey, stageKey, stageTone } from "../helpers/pairing";
import { useI18n } from "../i18n";
import { spacing, useThemeColors } from "../theme";
import { Badge, Card } from "./ui";

export function TaskRow({
  task,
  onPress,
  highlighted = false,
}: {
  task: MobileTaskSummary;
  onPress: () => void;
  highlighted?: boolean;
}) {
  const { t } = useI18n();
  const colors = useThemeColors();
  const reportKey = reportStateKey(task.latest_report?.state);
  return (
    <Pressable onPress={onPress} accessibilityRole="button">
      <Card
        style={
          highlighted
            ? { borderColor: colors.accent, borderWidth: 1.5 }
            : undefined
        }
      >
        <View style={styles.row}>
          <Text
            numberOfLines={1}
            style={[styles.title, { color: colors.ink }]}
          >
            {task.title}
          </Text>
          <Badge
            label={t(stageKey(task.stage))}
            tone={
              stageTone(task.stage) === "neutral"
                ? "neutral"
                : stageTone(task.stage)
            }
          />
        </View>
        {task.latest_report?.summary ? (
          <Text
            numberOfLines={2}
            style={[styles.summary, { color: colors.inkMuted }]}
          >
            {task.latest_report.summary}
          </Text>
        ) : null}
        <View style={styles.metaRow}>
          {reportKey ? (
            <Text style={{ color: colors.inkSubtle, fontSize: 11 }}>
              {t(reportKey)}
            </Text>
          ) : null}
          {task.pending_attention ? (
            <Text style={{ color: colors.warning, fontSize: 11 }}>
              {t("inbox.needsYou")}
            </Text>
          ) : null}
        </View>
      </Card>
    </Pressable>
  );
}

const styles = StyleSheet.create({
  row: {
    flexDirection: "row",
    alignItems: "center",
    gap: spacing.sm,
  },
  title: { flex: 1, fontSize: 14, fontWeight: "600" },
  summary: { fontSize: 12, lineHeight: 18 },
  metaRow: {
    flexDirection: "row",
    flexWrap: "wrap",
    gap: spacing.sm,
  },
});
