import { useState } from "react";
import { StyleSheet, Text, TextInput, View } from "react-native";
import type {
  MobileAttention,
  MobileAttentionRespondBody,
} from "../api/contracts";
import {
  attentionKindKey,
  attentionOptions,
} from "../helpers/pairing";
import { useI18n } from "../i18n";
import { radii, spacing, useThemeColors } from "../theme";
import { AppButton, Badge, Card } from "./ui";

export function AttentionCard({
  attention,
  busy = false,
  highlighted = false,
  onRespond,
}: {
  attention: MobileAttention;
  busy?: boolean;
  highlighted?: boolean;
  onRespond: (body: MobileAttentionRespondBody) => void;
}) {
  const { t } = useI18n();
  const colors = useThemeColors();
  const [answer, setAnswer] = useState("");
  const options = attentionOptions(attention.options);
  const isApproval = attention.kind === "approval";

  const submitAnswer = () => {
    const text = answer.trim();
    if (!text || busy) return;
    onRespond({ answer: text });
  };

  return (
    <Card
      style={
        highlighted
          ? { borderColor: colors.accent, borderWidth: 1.5 }
          : undefined
      }
    >
      <View style={styles.headerRow}>
        <Badge label={t(attentionKindKey(attention.kind))} tone="accent" />
        {attention.task_title ? (
          <Text
            numberOfLines={1}
            style={[styles.taskTitle, { color: colors.inkSubtle }]}
          >
            {attention.task_title}
          </Text>
        ) : null}
      </View>
      <Text style={[styles.actionText, { color: colors.ink }]}>
        {attention.human_action}
      </Text>

      {isApproval ? (
        <View style={styles.row}>
          <AppButton
            label={t("attention.allowOnce")}
            onPress={() => onRespond({ outcome: "allowed-once" })}
            disabled={busy}
            style={{ flex: 1 }}
          />
          <AppButton
            label={t("attention.reject")}
            onPress={() => onRespond({ outcome: "rejected" })}
            variant="outline"
            disabled={busy}
            style={{ flex: 1 }}
          />
        </View>
      ) : (
        <>
          {options.length > 0 ? (
            <View style={styles.rowWrap}>
              {options.map((option) => (
                <AppButton
                  key={option.value}
                  label={option.label}
                  variant="outline"
                  disabled={busy}
                  onPress={() => onRespond({ option: option.value })}
                />
              ))}
            </View>
          ) : null}
          <View style={styles.answerRow}>
            <TextInput
              value={answer}
              onChangeText={setAnswer}
              placeholder={t("attention.answerPlaceholder")}
              placeholderTextColor={colors.inkSubtle}
              aria-label={t("attention.answerPlaceholder")}
              style={[
                styles.input,
                {
                  color: colors.ink,
                  backgroundColor: colors.surface,
                  borderColor: colors.line,
                },
              ]}
              onSubmitEditing={submitAnswer}
              returnKeyType="send"
              editable={!busy}
            />
            <AppButton
              label={t("attention.sendAnswer")}
              onPress={submitAnswer}
              disabled={busy || !answer.trim()}
            />
          </View>
        </>
      )}
    </Card>
  );
}

const styles = StyleSheet.create({
  headerRow: {
    flexDirection: "row",
    alignItems: "center",
    gap: spacing.sm,
  },
  taskTitle: { flex: 1, fontSize: 11 },
  actionText: { fontSize: 13, lineHeight: 20 },
  row: { flexDirection: "row", gap: spacing.sm },
  rowWrap: { flexDirection: "row", flexWrap: "wrap", gap: spacing.sm },
  answerRow: { flexDirection: "row", alignItems: "center", gap: spacing.sm },
  input: {
    flex: 1,
    minHeight: 44,
    borderWidth: StyleSheet.hairlineWidth,
    borderRadius: radii.sm,
    paddingHorizontal: 12,
    fontSize: 13,
  },
});
