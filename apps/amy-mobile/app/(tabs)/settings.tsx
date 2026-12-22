import Constants from "expo-constants";
import type { ReactNode } from "react";
import {
  Alert,
  Image,
  Linking,
  ScrollView,
  StyleSheet,
  Text,
  View,
} from "react-native";
import { SafeAreaView } from "react-native-safe-area-context";
import {
  BellIcon,
  BellOffIcon,
  CheckIcon,
  GlobeIcon,
  InfoIcon,
  LogoutIcon,
  ServerIcon,
  SettingsIcon,
  SmartphoneIcon,
  UserIcon,
} from "../../src/components/icons";
import { AppButton, Card } from "../../src/components/ui";
import { ConnectionBadge } from "../../src/components/ConnectionBadge";
import { connectionModeFor } from "../../src/helpers/connection";
import { useLogoutDevice, useMeQuery } from "../../src/hooks/queries";
import { useI18n, type Lang } from "../../src/i18n";
import { usePushController, pushStateMessage } from "../../src/push/usePushController";
import { useSession } from "../../src/session/store";
import { radii, spacing, useThemeColors } from "../../src/theme";

function CardTitle({ icon, title }: { icon: ReactNode; title: string }) {
  const colors = useThemeColors();
  return (
    <View style={styles.cardTitleRow}>
      {icon}
      <Text style={[styles.cardTitle, { color: colors.ink }]}>{title}</Text>
    </View>
  );
}

function InfoRow({
  icon,
  label,
  value,
}: {
  icon: ReactNode;
  label: string;
  value: string;
}) {
  const colors = useThemeColors();
  return (
    <View style={styles.infoRow}>
      <View
        style={[styles.iconTile, { backgroundColor: colors.surfaceSunken }]}
      >
        {icon}
      </View>
      <View style={styles.infoText}>
        <Text style={[styles.label, { color: colors.inkSubtle }]}>{label}</Text>
        <Text numberOfLines={2} style={[styles.value, { color: colors.ink }]}>
          {value}
        </Text>
      </View>
    </View>
  );
}

export default function SettingsScreen() {
  const { t, lang, setLang } = useI18n();
  const colors = useThemeColors();
  const session = useSession();
  const me = useMeQuery();
  const push = usePushController();
  const logout = useLogoutDevice();
  const version = Constants.expoConfig?.version ?? "0.1.0";
  const connection = connectionModeFor(session.baseUrl);
  const pushNote = pushStateMessage(push.state, t);
  const pushBlocked =
    push.state === "denied" ||
    push.state === "missing_project" ||
    push.state === "unsupported";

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
          <CardTitle
            icon={<SmartphoneIcon size={16} color={colors.accentInk} />}
            title={t("settings.deviceTitle")}
          />
          <InfoRow
            icon={<UserIcon size={16} color={colors.inkMuted} />}
            label={t("settings.user")}
            value={me.data?.user?.name ?? "—"}
          />
          <InfoRow
            icon={<SmartphoneIcon size={16} color={colors.inkMuted} />}
            label={t("settings.device")}
            value={me.data?.device?.name ?? session.device?.name ?? "—"}
          />
          <View style={styles.infoRow}>
            <View
              style={[styles.iconTile, { backgroundColor: colors.surfaceSunken }]}
            >
              <GlobeIcon size={16} color={colors.inkMuted} />
            </View>
            <View style={styles.infoText}>
              <Text style={[styles.label, { color: colors.inkSubtle }]}>
                {t("settings.connection")}
              </Text>
              <View style={{ marginTop: 2 }}>
                <ConnectionBadge baseUrl={session.baseUrl} />
              </View>
              <Text
                style={{
                  color: colors.inkSubtle,
                  fontSize: 11,
                  lineHeight: 15,
                  marginTop: 2,
                }}
              >
                {t(connection.hintKey)}
              </Text>
            </View>
          </View>
          <InfoRow
            icon={<ServerIcon size={16} color={colors.inkMuted} />}
            label={t("settings.server")}
            value={session.baseUrl ?? "—"}
          />
        </Card>

        <Card>
          <CardTitle
            icon={<BellIcon size={16} color={colors.accentInk} />}
            title={t("settings.notificationsTitle")}
          />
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
              icon={<BellOffIcon size={15} color={colors.ink} />}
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
              icon={<BellIcon size={15} color={colors.inkInverse} />}
              onPress={() => void enablePush()}
              loading={push.busy}
              disabled={pushBlocked}
            />
          )}
          {push.state === "denied" ? (
            <AppButton
              label={t("settings.openSystemSettings")}
              icon={<SettingsIcon size={15} color={colors.ink} />}
              variant="outline"
              onPress={() => void Linking.openSettings().catch(() => {})}
            />
          ) : null}
          {push.message ? (
            <Text style={{ color: colors.danger, fontSize: 12 }}>
              {push.message}
            </Text>
          ) : null}
        </Card>

        <Card>
          <CardTitle
            icon={<GlobeIcon size={16} color={colors.accentInk} />}
            title={t("settings.language")}
          />
          <View style={styles.langRow}>
            {(["zh", "en"] as Lang[]).map((item) => (
              <AppButton
                key={item}
                label={item === "zh" ? "中文" : "English"}
                icon={
                  lang === item ? (
                    <CheckIcon size={15} color={colors.inkInverse} />
                  ) : undefined
                }
                variant={lang === item ? "primary" : "outline"}
                onPress={() => setLang(item)}
                style={{ flex: 1 }}
              />
            ))}
          </View>
        </Card>

        <Card>
          <View style={styles.aboutRow}>
            <Image
              source={require("../../assets/images/icon.png")}
              style={styles.aboutIcon}
              accessibilityLabel="Amy"
            />
            <View style={styles.infoText}>
              <CardTitle
                icon={<InfoIcon size={16} color={colors.accentInk} />}
                title={t("settings.about")}
              />
              <Text style={{ color: colors.inkSubtle, fontSize: 12 }}>
                {t("settings.version", { version })}
              </Text>
            </View>
          </View>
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
          icon={<LogoutIcon size={16} color={colors.danger} />}
          variant="danger"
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
  cardTitleRow: {
    flexDirection: "row",
    alignItems: "center",
    gap: 6,
  },
  cardTitle: { fontSize: 15, fontWeight: "700" },
  infoRow: {
    flexDirection: "row",
    alignItems: "center",
    gap: spacing.sm,
  },
  iconTile: {
    width: 34,
    height: 34,
    borderRadius: radii.sm,
    alignItems: "center",
    justifyContent: "center",
  },
  infoText: { flex: 1, gap: 1 },
  label: { fontSize: 11 },
  value: { fontSize: 13 },
  langRow: { flexDirection: "row", gap: spacing.sm },
  aboutRow: {
    flexDirection: "row",
    alignItems: "center",
    gap: spacing.md,
  },
  aboutIcon: { width: 44, height: 44, borderRadius: radii.md },
});
