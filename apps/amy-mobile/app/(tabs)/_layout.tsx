import { Redirect, Tabs } from "expo-router";
import type { ComponentType } from "react";
import { StyleSheet, View } from "react-native";
import {
  InboxIcon,
  SettingsIcon,
  SparkIcon,
  TasksIcon,
  type IconProps,
} from "../../src/components/icons";
import { useInboxQuery } from "../../src/hooks/queries";
import { useI18n } from "../../src/i18n";
import { useSession } from "../../src/session/store";
import { radii, useThemeColors } from "../../src/theme";

function TabIcon({
  focused,
  color,
  Icon,
}: {
  focused: boolean;
  color: string;
  Icon: ComponentType<IconProps>;
}) {
  const colors = useThemeColors();
  return (
    <View
      style={[
        styles.iconPill,
        focused && { backgroundColor: colors.accentSoft },
      ]}
    >
      <Icon
        size={21}
        color={color}
        strokeWidth={focused ? 1.9 : 1.5}
      />
    </View>
  );
}

export default function TabsLayout() {
  const { t } = useI18n();
  const colors = useThemeColors();
  const token = useSession((state) => state.token);
  const inbox = useInboxQuery();
  const pendingCount = inbox.data?.attentions.length ?? 0;

  if (!token) return <Redirect href="/pair" />;

  return (
    <Tabs
      screenOptions={{
        headerShown: false,
        tabBarActiveTintColor: colors.accent,
        tabBarInactiveTintColor: colors.inkSubtle,
        tabBarLabelStyle: styles.label,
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
          tabBarBadge: pendingCount > 0 ? pendingCount : undefined,
          tabBarBadgeStyle: {
            backgroundColor: colors.accent,
            color: colors.inkInverse,
            fontSize: 10,
            fontWeight: "700",
          },
          tabBarIcon: ({ focused }) => (
            <TabIcon
              focused={focused}
              color={focused ? colors.accent : colors.inkSubtle}
              Icon={InboxIcon}
            />
          ),
        }}
      />
      <Tabs.Screen
        name="tasks"
        options={{
          title: t("tabs.tasks"),
          tabBarIcon: ({ focused }) => (
            <TabIcon
              focused={focused}
              color={focused ? colors.accent : colors.inkSubtle}
              Icon={TasksIcon}
            />
          ),
        }}
      />
      <Tabs.Screen
        name="memory"
        options={{
          title: t("tabs.memory"),
          tabBarIcon: ({ focused }) => (
            <TabIcon
              focused={focused}
              color={focused ? colors.accent : colors.inkSubtle}
              Icon={SparkIcon}
            />
          ),
        }}
      />
      <Tabs.Screen
        name="settings"
        options={{
          title: t("tabs.settings"),
          tabBarIcon: ({ focused }) => (
            <TabIcon
              focused={focused}
              color={focused ? colors.accent : colors.inkSubtle}
              Icon={SettingsIcon}
            />
          ),
        }}
      />
    </Tabs>
  );
}

const styles = StyleSheet.create({
  iconPill: {
    width: 44,
    height: 28,
    borderRadius: radii.pill,
    alignItems: "center",
    justifyContent: "center",
  },
  label: { fontSize: 11, fontWeight: "600" },
});
