import Constants from "expo-constants";
import {
  Alert,
  ScrollView,
  StyleSheet,
  Text,
  View,
} from "react-native";
import { SafeAreaView } from "react-native-safe-area-context";
import { AppButton, Card } from "../../src/components/ui";
import { useLogoutDevice, useMeQuery } from "../../src/hooks/queries";
import { useI18n, type Lang } from "../../src/i18n";
import { usePushController, pushStateMessage } from "../../src/push/usePushController";
import { useSession } from "../../src/session/store";
import { spacing, useThemeColors } from "../../src/theme";

export default function SettingsScreen() {
  const { t, lang, setLang } = useI18n();
  const colors = useThemeColors();
  const session = useSession();
  const me = useMeQuery();
  const push = usePushController();
  const logout = useLogoutDevice();
  const version = Constants.expoConfig?.version ?? "0.1.0";
  const pushNote = pushStateMessage(push.state, t);

  const askLogout = () => {
    Alert.alert(
      t("settings.logoutConfirmTitle"),
      t("settings.logoutConfirmMessage"),
      [
        { text: t("cancel"), style: "cancel" },
        {
          text: t("settings.logout"),
          style: "destructive",
          onPress: () => logout.mutate(),
        },
      ],
    );
  };

  const askDisablePush = () => {
    Alert.alert(
      t("settings.disablePushConfirmTitle"),
      t("settings.disablePushConfirmMessage"),
      [
        { text: t("cancel"), style: "cancel" },
        {
          text: t("settings.disableNotifications"),
          style: "destructive",
          onPress: () => void push.disable(),
        },
      ],
    );
  };

  const enablePush = () => push.enable();

  return (
    <SafeAreaView
      style={[styles.safe, { backgroundColor: colors.canvas }]}
      edges={["top"]}
    >
      <ScrollView contentContainerStyle={styles.content}>
        <Text style={[styles.title, { color: colors.ink }]}>
          {t("settings.title")}
        </Text>

        <Card>
          <Text style={[styles.cardTitle, { color: colors.ink }]}>
            {t("settings.deviceTitle")}
          </Text>
          <View style={styles.row}>
            <Text style={[styles.label, { color: colors.inkSubtle }]}>
              {t("settings.user")}
            </Text>
            <Text style={[styles.value, { color: colors.ink }]}>
              {me.data?.user?.name ?? "—"}
            </Text>
          </View>
          <View style={styles.row}>
            <Text style={[styles.label, { color: colors.inkSubtle }]}>
              {t("settings.device")}
            </Text>
            <Text style={[styles.value, { color: colors.ink }]}>
              {me.data?.device?.name ?? session.device?.name ?? "—"}
            </Text>
          </View>
          <View style={styles.row}>
            <Text style={[styles.label, { color: colors.inkSubtle }]}>
              {t("settings.server")}
            </Text>
            <Text
              numberOfLines={2}
              style={[styles.value, { color: colors.ink }]}
            >
              {session.baseUrl ?? "—"}
            </Text>
          </View>
        </Card>

        <Card>
          <Text style={[styles.cardTitle, { color: colors.ink }]}>
            {t("settings.notificationsTitle")}
          </Text>
          <Text style={{ color: colors.inkMuted, fontSize: 13 }}>
            {push.state === "on"
              ? t("settings.notificationsOn")
              : push.state === "checking"
                ? t("loading")
                : pushNote ?? t("settings.notificationsOff")}
          </Text>
          {push.state === "on" ? (
            <AppButton
              label={
                push.busy
                  ? t("settings.working")
                  : t("settings.disableNotifications")
              }
              variant="outline"
              onPress={askDisablePush}
              loading={push.busy}
            />
          ) : (
            <AppButton
              label={
                push.busy
                  ? t("settings.working")
                  : t("settings.enableNotifications")
              }
              onPress={() => void enablePush()}
              loading={push.busy}
              disabled={
                push.state === "denied" ||
                push.state === "missing_project" ||
                push.state === "unsupported"
              }
            />
          )}
          {push.message ? (
            <Text style={{ color: colors.danger, fontSize: 12 }}>
              {push.message}
            </Text>
          ) : null}
        </Card>

        <Card>
          <Text style={[styles.cardTitle, { color: colors.ink }]}>
            {t("settings.language")}
          </Text>
          <View style={styles.langRow}>
            {(["zh", "en"] as Lang[]).map((item) => (
              <AppButton
                key={item}
                label={item === "zh" ? "中文" : "English"}
                variant={lang === item ? "primary" : "outline"}
                onPress={() => setLang(item)}
                style={{ flex: 1 }}
              />
            ))}
          </View>
        </Card>

        <Card>
          <Text style={[styles.cardTitle, { color: colors.ink }]}>
            {t("settings.about")}
          </Text>
          <Text style={{ color: colors.inkSubtle, fontSize: 12 }}>
            {t("settings.version", { version })}
          </Text>
        </Card>

        {logout.isError ? (
          <Text style={{ color: colors.danger, fontSize: 12 }}>
            {t("settings.logoutFailed", {
              msg: (logout.error as Error).message,
            })}
          </Text>
        ) : null}
        <AppButton
          label={
            logout.isPending ? t("settings.working") : t("settings.logout")
          }
          variant="outline"
          onPress={askLogout}
          loading={logout.isPending}
        />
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
  title: { fontSize: 28, fontWeight: "700" },
  cardTitle: { fontSize: 15, fontWeight: "700" },
  row: { gap: 2 },
  label: { fontSize: 11 },
  value: { fontSize: 13 },
  langRow: { flexDirection: "row", gap: spacing.sm },
});
