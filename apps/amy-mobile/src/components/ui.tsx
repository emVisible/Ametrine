import type { ReactNode } from "react";
import {
  ActivityIndicator,
  Pressable,
  StyleSheet,
  Text,
  TextInput,
  View,
  type DimensionValue,
  type StyleProp,
  type TextInputProps,
  type TextStyle,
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
  icon,
}: {
  label: string;
  tone?: Tone;
  icon?: ReactNode;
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
      {icon}
      <Text style={[styles.badgeText, { color: palette.fg }]}>{label}</Text>
    </View>
  );
}

export function SectionHeader({
  icon,
  title,
  count,
  style,
}: {
  icon?: ReactNode;
  title: string;
  count?: number | string;
  style?: StyleProp<ViewStyle>;
}) {
  const colors = useThemeColors();
  return (
    <View style={[styles.sectionHeader, style]}>
      {icon}
      <Text style={[styles.sectionTitle, { color: colors.ink }]}>{title}</Text>
      {count !== undefined ? (
        <View
          style={[
            styles.countPill,
            { backgroundColor: colors.surfaceSunken, borderColor: colors.line },
          ]}
        >
          <Text style={[styles.countText, { color: colors.inkSubtle }]}>
            {count}
          </Text>
        </View>
      ) : null}
    </View>
  );
}

export function AppButton({
  label,
  onPress,
  variant = "primary",
  disabled = false,
  loading = false,
  icon,
  style,
}: {
  label: string;
  onPress: () => void;
  variant?: "primary" | "outline" | "danger" | "ghost";
  disabled?: boolean;
  loading?: boolean;
  icon?: ReactNode;
  style?: StyleProp<ViewStyle>;
}) {
  const colors = useThemeColors();
  const palette =
    variant === "primary"
      ? { bg: colors.accent, border: colors.accent, fg: colors.inkInverse }
      : variant === "danger"
        ? { bg: "transparent", border: colors.danger, fg: colors.danger }
        : variant === "outline"
          ? { bg: "transparent", border: colors.line, fg: colors.ink }
          : { bg: "transparent", border: "transparent", fg: colors.accentInk };
  const disabledStyle = { opacity: disabled || loading ? 0.5 : 1 };
  return (
    <Pressable
      accessibilityRole="button"
      accessibilityLabel={label}
      disabled={disabled || loading}
      onPress={onPress}
      style={({ pressed }) => [
        styles.button,
        {
          backgroundColor: palette.bg,
          borderColor: palette.border,
          opacity: pressed ? 0.82 : 1,
        },
        disabledStyle,
        style,
      ]}
    >
      <View style={styles.buttonInner}>
        {loading ? (
          <ActivityIndicator color={palette.fg} size="small" />
        ) : (
          icon
        )}
        <Text style={[styles.buttonText, { color: palette.fg }]}>
          {label}
        </Text>
      </View>
    </Pressable>
  );
}

export function IconButton({
  icon,
  onPress,
  accessibilityLabel,
  disabled = false,
  loading = false,
  style,
}: {
  icon: ReactNode;
  onPress: () => void;
  accessibilityLabel: string;
  disabled?: boolean;
  loading?: boolean;
  style?: StyleProp<ViewStyle>;
}) {
  const colors = useThemeColors();
  return (
    <Pressable
      accessibilityRole="button"
      accessibilityLabel={accessibilityLabel}
      disabled={disabled || loading}
      onPress={onPress}
      hitSlop={6}
      style={({ pressed }) => [
        styles.iconButton,
        {
          backgroundColor: colors.surface,
          borderColor: colors.line,
          opacity: pressed ? 0.7 : disabled ? 0.45 : 1,
        },
        style,
      ]}
    >
      {loading ? (
        <ActivityIndicator size="small" color={colors.accent} />
      ) : (
        icon
      )}
    </Pressable>
  );
}

export function TextField({
  label,
  error,
  hint,
  style,
  inputStyle,
  ...inputProps
}: TextInputProps & {
  label?: string;
  error?: string;
  hint?: string;
  style?: StyleProp<ViewStyle>;
  inputStyle?: StyleProp<TextStyle>;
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
          inputStyle,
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

export function InlineError({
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
        styles.inlineError,
        { backgroundColor: colors.dangerSoft, borderColor: colors.danger },
      ]}
    >
      <Text role="alert" style={{ color: colors.danger, fontSize: 12, flex: 1 }}>
        {message}
      </Text>
      {onRetry && retryLabel ? (
        <Pressable
          accessibilityRole="button"
          accessibilityLabel={retryLabel}
          onPress={onRetry}
          hitSlop={8}
        >
          <Text style={{ color: colors.accentInk, fontSize: 12, fontWeight: "600" }}>
            {retryLabel}
          </Text>
        </Pressable>
      ) : null}
    </View>
  );
}

export function EmptyState({
  icon,
  title,
}: {
  icon?: ReactNode;
  title: string;
}) {
  const colors = useThemeColors();
  return (
    <View
      style={[
        styles.emptyState,
        { backgroundColor: colors.surface, borderColor: colors.line },
      ]}
    >
      {icon ? (
        <View
          style={[
            styles.emptyIcon,
            { backgroundColor: colors.surfaceSunken },
          ]}
        >
          {icon}
        </View>
      ) : null}
      <Text
        style={{ color: colors.inkSubtle, fontSize: 12, textAlign: "center" }}
      >
        {title}
      </Text>
    </View>
  );
}

function SkeletonBar({
  width,
  height = 12,
}: {
  width: DimensionValue;
  height?: number;
}) {
  const colors = useThemeColors();
  return (
    <View
      style={{
        width,
        height,
        borderRadius: radii.sm,
        backgroundColor: colors.surfaceSunken,
      }}
    />
  );
}

/** 安静的首屏加载占位，避免把加载态堆成文字。 */
export function SkeletonCard({ lines = 3 }: { lines?: number }) {
  const widths = ["44%", "92%", "72%", "58%"] as const;
  return (
    <Card>
      <SkeletonBar width="38%" height={14} />
      {Array.from({ length: lines }).map((_, index) => (
        <SkeletonBar
          key={index}
          width={widths[index % widths.length] ?? "72%"}
        />
      ))}
    </Card>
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
    flexDirection: "row",
    alignItems: "center",
    gap: 4,
    borderRadius: radii.pill,
    borderWidth: StyleSheet.hairlineWidth,
    paddingHorizontal: 8,
    paddingVertical: 3,
  },
  badgeText: { fontSize: 11, fontWeight: "600" },
  sectionHeader: {
    flexDirection: "row",
    alignItems: "center",
    gap: 6,
    marginTop: spacing.xs,
  },
  sectionTitle: { fontSize: 15, fontWeight: "700" },
  countPill: {
    borderRadius: radii.pill,
    borderWidth: StyleSheet.hairlineWidth,
    paddingHorizontal: 7,
    paddingVertical: 1,
  },
  countText: { fontSize: 11, fontWeight: "600" },
  button: {
    minHeight: 44,
    borderRadius: radii.sm,
    borderWidth: StyleSheet.hairlineWidth,
    paddingHorizontal: 14,
    alignItems: "center",
    justifyContent: "center",
  },
  buttonInner: {
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "center",
    gap: 6,
  },
  buttonText: { fontSize: 13, fontWeight: "600" },
  iconButton: {
    width: 44,
    height: 44,
    borderRadius: radii.sm,
    borderWidth: StyleSheet.hairlineWidth,
    alignItems: "center",
    justifyContent: "center",
  },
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
  inlineError: {
    flexDirection: "row",
    alignItems: "center",
    gap: spacing.sm,
    borderWidth: StyleSheet.hairlineWidth,
    borderRadius: radii.sm,
    paddingHorizontal: spacing.sm,
    paddingVertical: 6,
  },
  emptyState: {
    alignItems: "center",
    gap: spacing.sm,
    borderWidth: StyleSheet.hairlineWidth,
    borderRadius: radii.md,
    paddingVertical: spacing.xl,
    paddingHorizontal: spacing.lg,
  },
  emptyIcon: {
    width: 44,
    height: 44,
    borderRadius: radii.pill,
    alignItems: "center",
    justifyContent: "center",
  },
});
