import { Ionicons } from "@expo/vector-icons";
import { Redirect, Tabs } from "expo-router";
import { useI18n } from "../../src/i18n";
import { useSession } from "../../src/session/store";
import { useThemeColors } from "../../src/theme";

export default function TabsLayout() {
  const { t } = useI18n();
  const colors = useThemeColors();
  const token = useSession((state) => state.token);

  if (!token) return <Redirect href="/pair" />;

  return (
    <Tabs
      screenOptions={{
        headerShown: false,
        tabBarActiveTintColor: colors.accent,
        tabBarInactiveTintColor: colors.inkSubtle,
        tabBarStyle: {
          backgroundColor: colors.surface,
          borderTopColor: colors.line,
        },
        sceneStyle: { backgroundColor: colors.canvas },
      }}
    >
      <Tabs.Screen
        name="index"
        options={{
          title: t("tabs.inbox"),
          tabBarIcon: ({ color, size }) => (
            <Ionicons
              name="mail-unread-outline"
              color={typeof color === "string" ? color : colors.ink}
              size={size}
            />
          ),
        }}
      />
      <Tabs.Screen
        name="tasks"
        options={{
          title: t("tabs.tasks"),
          tabBarIcon: ({ color, size }) => (
            <Ionicons
              name="list-outline"
              color={typeof color === "string" ? color : colors.ink}
              size={size}
            />
          ),
        }}
      />
      <Tabs.Screen
        name="settings"
        options={{
          title: t("tabs.settings"),
          tabBarIcon: ({ color, size }) => (
            <Ionicons
              name="settings-outline"
              color={typeof color === "string" ? color : colors.ink}
              size={size}
            />
          ),
        }}
      />
    </Tabs>
  );
}
