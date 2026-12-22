import { StyleSheet, Text, View } from "react-native";
import { connectionModeFor } from "../helpers/connection";
import { useI18n } from "../i18n";
import { useSession } from "../session/store";
import { radii, useThemeColors } from "../theme";

/** 当前连接方式提示：让用户一眼知道 Amy 正通过 Tailscale/本机转发/局域网/HTTPS 反代访问 Ametrine。 */
export function ConnectionBadge({
  baseUrl,
  showHost = false,
}: {
  baseUrl?: string | null;
  showHost?: boolean;
}) {
  const { t } = useI18n();
  const colors = useThemeColors();
  const sessionBaseUrl = useSession((state) => state.baseUrl);
  const mode = connectionModeFor(baseUrl ?? sessionBaseUrl);
  if (mode.kind === "none") return null;

  const tone =
    mode.kind === "tailscale"
      ? {
          dot: colors.success,
          background: colors.successSoft,
          text: colors.ink,
        }
      : mode.kind === "localhost"
        ? {
            dot: colors.warning,
            background: colors.warningSoft,
            text: colors.ink,
          }
        : {
            dot: colors.accent,
            background: colors.accentSoft,
            text: colors.ink,
          };
  const label = t(mode.labelKey);
  const hint = t(mode.hintKey);

  return (
    <View
      testID="connection-badge"
      accessible
      accessibilityRole="text"
      accessibilityLabel={`${t("connection.label")}: ${label}. ${hint}`}
      style={[
        styles.pill,
        { backgroundColor: tone.background, borderColor: colors.line },
      ]}
    >
      <View style={[styles.dot, { backgroundColor: tone.dot }]} />
      <Text style={[styles.label, { color: tone.text }]}>{label}</Text>
      {showHost && mode.host ? (
        <Text
          numberOfLines={1}
          style={[styles.host, { color: colors.inkSubtle }]}
        >
          {mode.host}
        </Text>
      ) : null}
    </View>
  );
}

const styles = StyleSheet.create({
  pill: {
    alignSelf: "flex-start",
    flexDirection: "row",
    alignItems: "center",
    gap: 6,
    borderWidth: StyleSheet.hairlineWidth,
    borderRadius: radii.pill,
    paddingHorizontal: 10,
    paddingVertical: 4,
    maxWidth: "100%",
  },
  dot: { width: 6, height: 6, borderRadius: 3 },
  label: { fontSize: 11, fontWeight: "600" },
  host: { fontSize: 10, flexShrink: 1 },
});
