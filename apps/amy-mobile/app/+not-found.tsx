import { Link } from "expo-router";
import { StyleSheet, Text, View } from "react-native";
import { useI18n } from "../src/i18n";
import { useThemeColors } from "../src/theme";

export default function NotFoundScreen() {
  const { t } = useI18n();
  const colors = useThemeColors();
  return (
    <View style={[styles.container, { backgroundColor: colors.canvas }]}>
      <Text style={{ color: colors.ink, fontSize: 18, fontWeight: "600" }}>
        {t("notFound.title")}
      </Text>
      <Link
        href="/(tabs)"
        style={{ color: colors.accent, fontSize: 14, marginTop: 12 }}
      >
        {t("notFound.action")}
      </Link>
    </View>
  );
}

const styles = StyleSheet.create({
  container: {
    flex: 1,
    alignItems: "center",
    justifyContent: "center",
    padding: 24,
  },
});
