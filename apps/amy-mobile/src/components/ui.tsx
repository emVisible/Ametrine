import type { ReactNode } from "react";
import {
  ActivityIndicator,
  Pressable,
  StyleSheet,
  Text,
  TextInput,
  View,
  type StyleProp,
  type TextInputProps,
  type ViewStyle,
} from "react-native";
import { radii, spacing, useThemeColors, type ThemeColors } from "../theme";

type Tone = "neutral" | "accent" | "warning" | "danger" | "success";

function toneColors(colors: ThemeColors, tone: Tone) {
  switch (tone) {
    case "accent":
      return { bg: colors.accentSoft, fg: colors.accentInk, border: colors.accent };
    case "warning":
      return { bg: colors.warningSoft, fg: colors.warning, border: colors.warning };
    case "danger":
      return { bg: colors.dangerSoft, fg: colors.danger, border: colors.danger };
    case "success":
      return { bg: colors.successSoft, fg: colors.success, border: colors.success };
    default:
      return { bg: colors.surfaceSunken, fg: colors.inkMuted, border: colors.line };
  }
}

export function Card({
  children,
  style,
}: {
  children: ReactNode;
  style?: StyleProp<ViewStyle>;
}) {
  const colors = useThemeColors();
  return (
    <View
      style={[
        styles.card,
        { backgroundColor: colors.surface, borderColor: colors.line },
        style,
      ]}
    >
      {children}
    </View>
  );
}

export function Badge({
  label,
  tone = "neutral",
}: {
  label: string;
  tone?: Tone;
}) {
  const colors = useThemeColors();
  const palette = toneColors(colors, tone);
  return (
    <View
      style={[
        styles.badge,
        { backgroundColor: palette.bg, borderColor: palette.border },
      ]}
    >
      <Text style={[styles.badgeText, { color: palette.fg }]}>{label}</Text>
    </View>
  );
}

export function AppButton({
  label,
  onPress,
  variant = "primary",
  disabled = false,
  loading = false,
  style,
}: {
  label: string;
  onPress: () => void;
  variant?: "primary" | "outline" | "danger" | "ghost";
  disabled?: boolean;
  loading?: boolean;
  style?: StyleProp<ViewStyle>;
}) {
  const colors = useThemeColors();
  const bg =
    variant === "primary"
      ? colors.accent
      : variant === "danger"
        ? colors.danger
        : "transparent";
  const border =
    variant === "outline" || variant === "ghost"
      ? variant === "outline"
        ? colors.line
        : "transparent"
      : bg;
  const fg =
    variant === "primary" || variant === "danger"
      ? colors.white
      : variant === "outline"
        ? colors.ink
        : colors.accentInk;
  const disabledStyle = { opacity: disabled || loading ? 0.5 : 1 };
  return (
    <Pressable
      accessibilityRole="button"
      disabled={disabled || loading}
      onPress={onPress}
      style={({ pressed }) => [
        styles.button,
        { backgroundColor: bg, borderColor: border, opacity: pressed ? 0.82 : 1 },
        disabledStyle,
        style,
      ]}
    >
      {loading ? (
        <ActivityIndicator color={fg} size="small" />
      ) : (
        <Text style={[styles.buttonText, { color: fg }]}>{label}</Text>
      )}
    </Pressable>
  );
}

export function TextField({
  label,
  error,
  hint,
  style,
  ...inputProps
}: TextInputProps & {
  label?: string;
  error?: string;
  hint?: string;
  style?: StyleProp<ViewStyle>;
}) {
  const colors = useThemeColors();
  return (
    <View style={[{ gap: 4 }, style]}>
      {label ? (
        <Text style={[styles.label, { color: colors.inkMuted }]}>{label}</Text>
      ) : null}
      <TextInput
        placeholderTextColor={colors.inkSubtle}
        style={[
          styles.input,
          {
            color: colors.ink,
            backgroundColor: colors.surface,
            borderColor: error ? colors.danger : colors.line,
          },
        ]}
        {...inputProps}
      />
      {error ? (
        <Text style={[styles.hint, { color: colors.danger }]}>{error}</Text>
      ) : hint ? (
        <Text style={[styles.hint, { color: colors.inkSubtle }]}>{hint}</Text>
      ) : null}
    </View>
  );
}

export function ErrorBox({
  message,
  onRetry,
  retryLabel,
}: {
  message: string;
  onRetry?: () => void;
  retryLabel?: string;
}) {
  const colors = useThemeColors();
  return (
    <View
      style={[
        styles.errorBox,
        { backgroundColor: colors.dangerSoft, borderColor: colors.danger },
      ]}
    >
      <Text role="alert" style={{ color: colors.danger, fontSize: 13 }}>
        {message}
      </Text>
      {onRetry && retryLabel ? (
        <AppButton
          label={retryLabel}
          onPress={onRetry}
          variant="outline"
          style={{ marginTop: spacing.sm }}
        />
      ) : null}
    </View>
  );
}

export function LoadingView({ label }: { label: string }) {
  const colors = useThemeColors();
  return (
    <View style={styles.centerBox}>
      <ActivityIndicator color={colors.accent} />
      <Text style={{ color: colors.inkSubtle, fontSize: 12 }}>{label}</Text>
    </View>
  );
}

export function EmptyText({ children }: { children: ReactNode }) {
  const colors = useThemeColors();
  return (
    <Text style={[styles.emptyText, { color: colors.inkSubtle }]}>
      {children}
    </Text>
  );
}

const styles = StyleSheet.create({
  card: {
    borderRadius: radii.md,
    borderWidth: StyleSheet.hairlineWidth,
    padding: spacing.md,
    gap: spacing.sm,
  },
  badge: {
    alignSelf: "flex-start",
    borderRadius: radii.pill,
    borderWidth: StyleSheet.hairlineWidth,
    paddingHorizontal: 8,
    paddingVertical: 3,
  },
  badgeText: { fontSize: 11, fontWeight: "600" },
  button: {
    minHeight: 44,
    borderRadius: radii.sm,
    borderWidth: StyleSheet.hairlineWidth,
    paddingHorizontal: 14,
    alignItems: "center",
    justifyContent: "center",
  },
  buttonText: { fontSize: 13, fontWeight: "600" },
  label: { fontSize: 12, fontWeight: "600" },
  input: {
    minHeight: 44,
    borderWidth: StyleSheet.hairlineWidth,
    borderRadius: radii.sm,
    paddingHorizontal: 12,
    paddingVertical: 10,
    fontSize: 14,
  },
  hint: { fontSize: 11, lineHeight: 16 },
  errorBox: {
    borderWidth: StyleSheet.hairlineWidth,
    borderRadius: radii.md,
    padding: spacing.md,
    gap: 4,
  },
  centerBox: {
    alignItems: "center",
    justifyContent: "center",
    paddingVertical: 32,
    gap: spacing.sm,
  },
  emptyText: { fontSize: 12, textAlign: "center", paddingVertical: 16 },
});
