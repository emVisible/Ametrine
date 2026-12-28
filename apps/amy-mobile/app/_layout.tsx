import { QueryClient, QueryClientProvider, focusManager } from "@tanstack/react-query";
import { DarkTheme, DefaultTheme, Stack, ThemeProvider } from "expo-router";
import * as SplashScreen from "expo-splash-screen";
import { StatusBar } from "expo-status-bar";
import { useEffect } from "react";
import { AppState, Platform, useColorScheme, type AppStateStatus } from "react-native";
import { SafeAreaProvider } from "react-native-safe-area-context";
import "react-native-reanimated";
import { I18nProvider, useI18n } from "../src/i18n";
import {
  configureNotificationHandler,
  setupAndroidChannel,
  syncPushRegistration,
} from "../src/push";
import { useNotificationNavigation } from "../src/push/hooks";
import { usePollingAlerts } from "../src/push/pollingAlerts";
import { useSession } from "../src/session/store";
import { palette } from "../src/theme";

export { ErrorBoundary } from "expo-router";

configureNotificationHandler();
void SplashScreen.preventAutoHideAsync().catch(() => {});

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      retry: false,
      staleTime: 10_000,
    },
  },
});

focusManager.setEventListener((handleFocus) => {
  if (Platform.OS === "web") return;
  const onChange = (state: AppStateStatus) => {
    handleFocus(state === "active");
  };
  const subscription = AppState.addEventListener("change", onChange);
  return () => subscription.remove();
});

function RootNavigator() {
  const { t, lang } = useI18n();
  const scheme = useColorScheme();
  const colors = scheme === "dark" ? palette.dark : palette.light;
  const baseUrl = useSession((state) => state.baseUrl);
  const token = useSession((state) => state.token);
  const hydrated = useSession((state) => state.hydrated);
  useNotificationNavigation();
  usePollingAlerts();

  useEffect(() => {
    if (!baseUrl || !token) return;
    void setupAndroidChannel(t("notifications.channelName")).catch(() => {});
    void syncPushRegistration({
      baseUrl,
      token,
      lang,
      channelName: t("notifications.channelName"),
    });
  }, [baseUrl, token, lang, t]);

  useEffect(() => {
    if (hydrated) {
      void SplashScreen.hideAsync().catch(() => {});
    }
  }, [hydrated]);

  if (!hydrated) return null;

  const base = scheme === "dark" ? DarkTheme : DefaultTheme;
  const navTheme = {
    ...base,
    colors: {
      ...base.colors,
      primary: colors.accent,
      background: colors.canvas,
      card: colors.surface,
      text: colors.ink,
      border: colors.line,
      notification: colors.accent,
    },
  };

  return (
    <ThemeProvider value={navTheme}>
      <StatusBar style={scheme === "dark" ? "light" : "dark"} />
      <Stack>
        <Stack.Screen name="pair" options={{ headerShown: false }} />
        <Stack.Screen name="(tabs)" options={{ headerShown: false }} />
        <Stack.Screen
          name="project/[id]"
          options={{
            title: t("project.title"),
            headerBackTitle: t("tabs.tasks"),
            headerStyle: { backgroundColor: colors.surface },
            headerTintColor: colors.accent,
            headerTitleStyle: { color: colors.ink },
          }}
        />
        <Stack.Screen
          name="task/[id]"
          options={{
            title: t("task.title"),
            headerBackTitle: t("tabs.inbox"),
            headerStyle: { backgroundColor: colors.surface },
            headerTintColor: colors.accent,
            headerTitleStyle: { color: colors.ink },
          }}
        />
      </Stack>
    </ThemeProvider>
  );
}

export default function RootLayout() {
  const hydrated = useSession((state) => state.hydrated);
  useEffect(() => {
    void useSession.getState().hydrate();
  }, []);

  return (
    <SafeAreaProvider>
      <QueryClientProvider client={queryClient}>
        <I18nProvider>
          {hydrated ? <RootNavigator /> : null}
        </I18nProvider>
      </QueryClientProvider>
    </SafeAreaProvider>
  );
}
