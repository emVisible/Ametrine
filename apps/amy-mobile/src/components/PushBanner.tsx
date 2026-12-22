import { StyleSheet, Text, View } from "react-native";
import { useI18n } from "../i18n";
import { spacing, useThemeColors } from "../theme";
import { usePushController, pushStateMessage } from "../push/usePushController";
import { AppButton, Card } from "./ui";

/** 收件箱顶部的通知开启横幅；只在未开启或需要说明时出现。 */
export function PushBanner() {
  const { t } = useI18n();
  const colors = useThemeColors();
  const push = usePushController();
  if (push.state === "checking" || push.state === "on") return null;
  const note = pushStateMessage(push.state, t);
  const canEnable = push.state === "off" || push.state === "error";
  return (
    <Card style={{ borderColor: colors.accent }}>
      <Text style={[styles.title, { color: colors.ink }]}>
        {t("inbox.pushTitle")}
      </Text>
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
          onPress={() => void push.enable()}
          loading={push.busy}
          style={{ alignSelf: "flex-start" }}
        />
      ) : null}
      {push.state === "denied" ? (
        <View style={styles.spacer} />
      ) : null}
    </Card>
  );
}

const styles = StyleSheet.create({
  title: { fontSize: 14, fontWeight: "600" },
  desc: { fontSize: 12, lineHeight: 18 },
  spacer: { height: spacing.xs },
});
