import { Linking, StyleSheet, Text, View } from "react-native";
import { useI18n } from "../i18n";
import { spacing, useThemeColors } from "../theme";
import { usePushController, pushStateMessage } from "../push/usePushController";
import { BellIcon, SettingsIcon } from "./icons";
import { AppButton, Card } from "./ui";

/** 收件箱顶部的通知开启横幅；只在未开启或需要说明时出现。 */
export function PushBanner() {
  const { t } = useI18n();
  const colors = useThemeColors();
  const push = usePushController();
  if (push.state === "checking" || push.state === "on") return null;
  const note = pushStateMessage(push.state, t);
  const canEnable = push.state === "off" || push.state === "error";
  const title = canEnable
    ? t("inbox.pushTitle")
    : t("settings.notificationsTitle");
  return (
    <Card style={{ borderColor: colors.accent }}>
      <View style={styles.titleRow}>
        <BellIcon size={16} color={colors.accentInk} />
        <Text style={[styles.title, { color: colors.ink }]}>
          {title}
        </Text>
      </View>
      <Text style={[styles.desc, { color: colors.inkSubtle }]}>
        {note || t("inbox.pushDesc")}
      </Text>
      {push.message ? (
        <Text style={{ color: colors.danger, fontSize: 12 }}>{push.message}</Text>
      ) : null}
      {canEnable ? (
        <AppButton
          label={
            push.busy ? t("inbox.pushWorking") : t("inbox.pushEnable")
          }
          icon={<BellIcon size={15} color={colors.inkInverse} />}
          onPress={() => void push.enable()}
          loading={push.busy}
          style={{ alignSelf: "flex-start" }}
        />
      ) : null}
      {push.state === "denied" ? (
        <AppButton
          label={t("settings.openSystemSettings")}
          icon={<SettingsIcon size={15} color={colors.ink} />}
          variant="outline"
          onPress={() => void Linking.openSettings().catch(() => {})}
          style={{ alignSelf: "flex-start" }}
        />
      ) : null}
    </Card>
  );
}

const styles = StyleSheet.create({
  titleRow: {
    flexDirection: "row",
    alignItems: "center",
    gap: spacing.xs,
  },
  title: { fontSize: 14, fontWeight: "600" },
  desc: { fontSize: 12, lineHeight: 18 },
});
