import { Link } from "expo-router";
import { StyleSheet, Text, View } from "react-native";
import { InfoIcon } from "../src/components/icons";
import { useI18n } from "../src/i18n";
import { radii, useThemeColors } from "../src/theme";

export default function NotFoundScreen() {
  const { t } = useI18n();
  const colors = useThemeColors();
  return (
    <View style={[styles.container, { backgroundColor: colors.canvas }]}>
      <View
        style={[styles.icon, { backgroundColor: colors.surfaceSunken }]}
      >
        <InfoIcon size={24} color={colors.inkSubtle} />
      </View>
      <Text style={{ color: colors.ink, fontSize: 18, fontWeight: "600" }}>
        {t("notFound.title")}
      </Text>
      <Link
        href="/"
        style={{ color: colors.accent, fontSize: 14, marginTop: 12, fontWeight: "600" }}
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
  icon: {
    width: 52,
    height: 52,
    borderRadius: radii.pill,
    alignItems: "center",
    justifyContent: "center",
    marginBottom: 12,
  },
});
