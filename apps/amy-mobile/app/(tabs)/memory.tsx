import { useState } from "react";
import {
  Alert,
  Pressable,
  RefreshControl,
  ScrollView,
  StyleSheet,
  Text,
  TextInput,
  View,
} from "react-native";
import { SafeAreaView } from "react-native-safe-area-context";
import type { MobileCompanion, MobileMemoryCard } from "../../src/api/contracts";
import { ConnectionBadge } from "../../src/components/ConnectionBadge";
import { SparkIcon } from "../../src/components/icons";
import {
  AppButton,
  Badge,
  Card,
  EmptyState,
  ErrorBox,
  InlineError,
  SectionHeader,
  SkeletonCard,
} from "../../src/components/ui";
import { formatLocalTime } from "../../src/helpers/pairing";
import {
  useMemoryActions,
  useMemoryCompanionsQuery,
  useMemoryConflictsQuery,
  useMemoryDigestQuery,
  useMemoryItemsQuery,
  useMemoryTimelineQuery,
} from "../../src/hooks/queries";
import { useMemorySync } from "../../src/hooks/useMemorySync";
import { useI18n, type MsgKey } from "../../src/i18n";
import { radii, spacing, useThemeColors, type ThemeColors } from "../../src/theme";

const STATUS_FILTERS = [
  { value: "all", key: "memory.filterAll" },
  { value: "active", key: "memory.filterActive" },
  { value: "candidate", key: "memory.filterCandidate" },
  { value: "archived", key: "memory.filterArchived" },
  { value: "withheld", key: "memory.filterWithheld" },
  { value: "retracted", key: "memory.filterRetracted" },
] as const;

const COMPANION_DOT: Record<string, string> = {
  rose: "#e11d48",
  amber: "#d97706",
  emerald: "#059669",
  sky: "#0284c7",
  violet: "#7c3aed",
  slate: "#64748b",
};

type Tone = "neutral" | "accent" | "warning" | "danger" | "success";

function statusTone(status: string): Tone {
  if (status === "active") return "success";
  if (status === "candidate" || status === "contested") return "warning";
  if (status === "retracted" || status === "rejected") return "danger";
  return "neutral";
}

function FilterChip({
  label,
  selected,
  onPress,
}: {
  label: string;
  selected: boolean;
  onPress: () => void;
}) {
  const colors = useThemeColors();
  return (
    <Pressable
      accessibilityRole="button"
      accessibilityState={{ selected }}
      onPress={onPress}
      style={[
        styles.chip,
        {
          borderColor: selected ? colors.accent : colors.line,
          backgroundColor: selected ? colors.accentSoft : colors.surface,
        },
      ]}
    >
      <Text
        style={[
          styles.chipText,
          { color: selected ? colors.accentInk : colors.inkMuted },
        ]}
      >
        {label}
      </Text>
    </Pressable>
  );
}

function MemoryItemCard({
  item,
  colors,
  t,
  actions,
  showActions = true,
}: {
  item: MobileMemoryCard;
  colors: ThemeColors;
  t: (key: MsgKey, vars?: Record<string, string | number>) => string;
  actions: ReturnType<typeof useMemoryActions>;
  showActions?: boolean;
}) {
  const [expanded, setExpanded] = useState(false);
  const body = item.text || item.summary || "";
  const meta = [item.memory_type, item.space];
  const updated = formatLocalTime(item.updated_at || item.observed_at || item.created_at);
  const forget = () => {
    Alert.alert(t("memory.forgetConfirmTitle"), t("memory.forgetConfirmMessage"), [
      { text: t("cancel"), style: "cancel" },
      {
        text: t("memory.forget"),
        style: "destructive",
        onPress: () => actions.forget.mutate(item.id),
      },
    ]);
  };
  const erase = () => {
    Alert.alert(t("memory.eraseConfirmTitle"), t("memory.eraseConfirmMessage"), [
      { text: t("cancel"), style: "cancel" },
      {
        text: t("memory.erase"),
        style: "destructive",
        onPress: () => actions.erase.mutate(item.id),
      },
    ]);
  };
  return (
    <Card>
      <View style={styles.itemHeader}>
        <Badge label={item.memory_type} tone={statusTone(item.status)} />
        <Text style={[styles.metaText, { color: colors.inkSubtle }]}>
          {item.space}
        </Text>
        {item.pinned ? (
          <Badge label={t("memory.filterActive")} tone="accent" />
        ) : null}
        <Text style={[styles.time, { color: colors.inkSubtle }]}>
          {item.status}
        </Text>
      </View>
      <Pressable
        onPress={() => setExpanded((v) => !v)}
        accessibilityRole="button"
        accessibilityLabel={body}
      >
        <Text
          numberOfLines={expanded ? undefined : 3}
          style={[styles.itemText, { color: colors.ink }]}
        >
          {item.summary || body}
        </Text>
        {expanded && item.summary && item.text !== item.summary ? (
          <Text style={[styles.itemText, { color: colors.inkMuted }]}>
            {item.text}
          </Text>
        ) : null}
      </Pressable>
      <View style={styles.itemFooter}>
        <Text style={[styles.metaText, { color: colors.inkSubtle }]}>
          {meta.join(" · ")}
          {updated ? ` · ${updated}` : ""}
        </Text>
      </View>
      {showActions && item.status === "active" ? (
        <View style={styles.actionRow}>
          <AppButton
            label={t("memory.helpful")}
            variant="outline"
            onPress={() => actions.feedback.mutate({ id: item.id, signal: "helpful" })}
            style={styles.smallButton}
          />
          <AppButton
            label={t("memory.wrong")}
            variant="outline"
            onPress={() => actions.feedback.mutate({ id: item.id, signal: "wrong" })}
            style={styles.smallButton}
          />
          <AppButton
            label={t("memory.withhold")}
            variant="outline"
            onPress={() => actions.withhold.mutate(item.id)}
            style={styles.smallButton}
          />
          <AppButton
            label={t("memory.forget")}
            variant="danger"
            onPress={forget}
            style={styles.smallButton}
          />
        </View>
      ) : null}
      {showActions && item.status === "withheld" ? (
        <View style={styles.actionRow}>
          <AppButton
            label={t("memory.restore")}
            variant="outline"
            onPress={() => actions.restore.mutate(item.id)}
            style={styles.smallButton}
          />
          <AppButton
            label={t("memory.forget")}
            variant="danger"
            onPress={forget}
            style={styles.smallButton}
          />
        </View>
      ) : null}
      {showActions && item.status === "retracted" ? (
        <View style={styles.actionRow}>
          <AppButton
            label={t("memory.erase")}
            variant="danger"
            onPress={erase}
            style={styles.smallButton}
          />
        </View>
      ) : null}
    </Card>
  );
}

export default function MemoryScreen() {
  useMemorySync(true);
  const { t } = useI18n();
  const colors = useThemeColors();
  const [companion, setCompanion] = useState("amy");
  const [statusFilter, setStatusFilter] = useState("all");
  const [query, setQuery] = useState("");
  const [newText, setNewText] = useState("");
  const [refreshing, setRefreshing] = useState(false);

  const companions = useMemoryCompanionsQuery();
  const digest = useMemoryDigestQuery(companion);
  const timeline = useMemoryTimelineQuery(companion);
  const candidates = useMemoryItemsQuery({ status: "candidate", limit: 50 });
  const conflicts = useMemoryConflictsQuery();
  const items = useMemoryItemsQuery({
    status: statusFilter === "all" ? undefined : statusFilter,
    q: query.trim() || undefined,
    limit: 100,
  });
  const actions = useMemoryActions();

  const companionItems: MobileCompanion[] = companions.data?.items?.length
    ? companions.data.items
    : [{ id: "amy", name: "Amy", space: "relationship:amy", color: "rose", is_default: true }];
  const activeCompanions = companionItems.filter((c) => !c.archived || c.id === companion);

  const refresh = async () => {
    setRefreshing(true);
    try {
      await Promise.all([
        companions.refetch(),
        digest.refetch(),
        timeline.refetch(),
        candidates.refetch(),
        conflicts.refetch(),
        items.refetch(),
      ]);
    } finally {
      setRefreshing(false);
    }
  };

  const actionError = [
    actions.remember,
    actions.accept,
    actions.reject,
    actions.resolve,
    actions.feedback,
    actions.withhold,
    actions.restore,
    actions.forget,
    actions.erase,
  ].find((m) => m.error)?.error as Error | undefined;

  const initialLoading =
    (!digest.data && digest.isLoading) ||
    (!items.data && items.isLoading) ||
    (!timeline.data && timeline.isLoading);

  const digestItems = digest.data?.items ?? [];
  const timelineItems = (timeline.data?.items ?? []).slice(0, 20);
  const candidateItems = candidates.data?.items ?? [];
  const conflictItems = conflicts.data?.conflicts ?? [];
  const allItems = items.data?.items ?? [];

  return (
    <SafeAreaView style={[styles.safe, { backgroundColor: colors.canvas }]} edges={["top"]}>
      <ScrollView
        testID="memory-screen"
        contentContainerStyle={styles.content}
        refreshControl={
          <RefreshControl refreshing={refreshing} onRefresh={() => void refresh()} tintColor={colors.accent} />
        }
      >
        <View style={styles.header}>
          <Text style={[styles.title, { color: colors.ink }]}>{t("memory.title")}</Text>
          <Text style={[styles.subtitle, { color: colors.inkSubtle }]}>{t("memory.subtitle")}</Text>
          <View style={{ marginTop: spacing.xs }}>
            <ConnectionBadge />
          </View>
        </View>

        <ScrollView
          horizontal
          showsHorizontalScrollIndicator={false}
          contentContainerStyle={styles.companionRow}
        >
          {activeCompanions.map((c) => {
            const selected = c.id === companion;
            return (
              <Pressable
                key={c.id}
                accessibilityRole="button"
                accessibilityLabel={c.name}
                accessibilityState={{ selected }}
                onPress={() => {
                  setCompanion(c.id);
                  setStatusFilter("all");
                }}
                style={[
                  styles.companionChip,
                  {
                    borderColor: selected ? colors.accent : colors.line,
                    backgroundColor: selected ? colors.accentSoft : colors.surface,
                  },
                ]}
              >
                <View
                  style={[
                    styles.companionDot,
                    { backgroundColor: COMPANION_DOT[c.color || "rose"] || COMPANION_DOT.rose },
                  ]}
                />
                <Text style={[styles.chipText, { color: selected ? colors.accentInk : colors.inkMuted }]}>
                  {c.name}
                </Text>
                {c.archived ? (
                  <Text style={[styles.archivedTag, { color: colors.inkSubtle }]}>
                    {t("memory.companionArchived")}
                  </Text>
                ) : null}
              </Pressable>
            );
          })}
        </ScrollView>

        {actionError ? (
          <InlineError
            message={t("memory.actionFailed", { msg: actionError.message })}
            retryLabel={t("retry")}
          />
        ) : null}

        {digest.isError && !digest.data ? (
          <ErrorBox
            message={t("memory.loadFailed", { msg: (digest.error as Error).message })}
            onRetry={() => void digest.refetch()}
            retryLabel={t("retry")}
          />
        ) : null}

        {initialLoading ? (
          <View style={styles.list}>
            <SkeletonCard lines={2} />
            <SkeletonCard lines={3} />
            <SkeletonCard lines={2} />
          </View>
        ) : (
          <>
            <SectionHeader
              icon={<SparkIcon size={15} color={colors.accent} />}
              title={t("memory.digestTitle")}
              count={digestItems.length}
            />
            {digestItems.length === 0 ? (
              <Card>
                <Text style={[styles.emptyText, { color: colors.inkSubtle }]}>
                  {t("memory.digestEmpty")}
                </Text>
              </Card>
            ) : (
              <Card>
                {digestItems.map((item, index) => (
                  <Text
                    key={item.id}
                    style={[
                      styles.digestItem,
                      { color: colors.ink },
                      index > 0 && { borderTopWidth: StyleSheet.hairlineWidth, borderTopColor: colors.line, paddingTop: spacing.sm },
                    ]}
                  >
                    <Text style={{ color: colors.inkSubtle }}>[{item.memory_type}] </Text>
                    {item.summary || item.text}
                  </Text>
                ))}
              </Card>
            )}

            <SectionHeader
              icon={<SparkIcon size={15} color={colors.accent} />}
              title={t("memory.timelineTitle")}
              count={timelineItems.length}
            />
            {timelineItems.length === 0 ? (
              <Card>
                <Text style={[styles.emptyText, { color: colors.inkSubtle }]}>
                  {t("memory.timelineEmpty")}
                </Text>
              </Card>
            ) : (
              <View style={styles.list}>
                {timelineItems.map((item) => (
                  <Card key={item.id}>
                    <View style={styles.itemHeader}>
                      <Text style={[styles.metaText, { color: colors.inkSubtle, fontWeight: "600" }]}>
                        {formatLocalTime(item.observed_at || item.valid_from || item.created_at) || "—"}
                      </Text>
                      <Badge label={item.memory_type} tone="accent" />
                    </View>
                    <Text style={[styles.itemText, { color: colors.ink }]}>
                      {item.summary || item.text}
                    </Text>
                  </Card>
                ))}
              </View>
            )}

            <SectionHeader
              icon={<SparkIcon size={15} color={colors.accent} />}
              title={t("memory.candidatesTitle")}
              count={candidateItems.length}
            />
            {candidateItems.length === 0 ? (
              <Card>
                <Text style={[styles.emptyText, { color: colors.inkSubtle }]}>
                  {t("memory.candidatesEmpty")}
                </Text>
              </Card>
            ) : (
              <View style={styles.list}>
                {candidateItems.map((item) => (
                  <View key={item.id} style={styles.candidateWrap}>
                    <MemoryItemCard item={item} colors={colors} t={t} actions={actions} showActions={false} />
                    <View style={styles.actionRow}>
                      <AppButton
                        label={t("memory.accept")}
                        onPress={() => actions.accept.mutate(item.id)}
                        style={styles.smallButton}
                      />
                      <AppButton
                        label={t("memory.reject")}
                        variant="outline"
                        onPress={() => actions.reject.mutate(item.id)}
                        style={styles.smallButton}
                      />
                    </View>
                  </View>
                ))}
              </View>
            )}

            <SectionHeader
              icon={<SparkIcon size={15} color={colors.accent} />}
              title={t("memory.conflictsTitle")}
              count={conflictItems.length}
            />
            {conflictItems.length === 0 ? (
              <Card>
                <Text style={[styles.emptyText, { color: colors.inkSubtle }]}>
                  {t("memory.conflictsEmpty")}
                </Text>
              </Card>
            ) : (
              <View style={styles.list}>
                {conflictItems.map((conflict) => (
                  <Card key={conflict.id}>
                    {conflict.items.map((item) => (
                      <Text
                        key={item.id}
                        style={[styles.itemText, { color: colors.ink, marginBottom: spacing.xs }]}
                      >
                        <Text style={{ color: colors.inkSubtle }}>[{item.memory_type}] </Text>
                        {item.text}
                      </Text>
                    ))}
                    <View style={styles.actionRow}>
                      <AppButton
                        label={t("memory.conflictKeepNew")}
                        variant="outline"
                        onPress={() => actions.resolve.mutate({ id: conflict.id, action: "keep_new" })}
                        style={styles.smallButton}
                      />
                      <AppButton
                        label={t("memory.conflictKeepOld")}
                        variant="outline"
                        onPress={() => actions.resolve.mutate({ id: conflict.id, action: "keep_old" })}
                        style={styles.smallButton}
                      />
                      <AppButton
                        label={t("memory.conflictKeepBoth")}
                        variant="outline"
                        onPress={() => actions.resolve.mutate({ id: conflict.id, action: "keep_both" })}
                        style={styles.smallButton}
                      />
                      <AppButton
                        label={t("memory.conflictRejectAll")}
                        variant="danger"
                        onPress={() => actions.resolve.mutate({ id: conflict.id, action: "reject_all" })}
                        style={styles.smallButton}
                      />
                    </View>
                  </Card>
                ))}
              </View>
            )}

            <SectionHeader
              icon={<SparkIcon size={15} color={colors.accent} />}
              title={t("memory.itemsTitle")}
              count={items.data?.total ?? allItems.length}
            />
            <TextInput
              value={query}
              onChangeText={setQuery}
              placeholder={t("memory.searchPlaceholder")}
              placeholderTextColor={colors.inkSubtle}
              style={[
                styles.input,
                { borderColor: colors.line, backgroundColor: colors.surface, color: colors.ink },
              ]}
            />
            <ScrollView horizontal showsHorizontalScrollIndicator={false} contentContainerStyle={styles.filterRow}>
              {STATUS_FILTERS.map((filter) => (
                <FilterChip
                  key={filter.value}
                  label={t(filter.key)}
                  selected={statusFilter === filter.value}
                  onPress={() => setStatusFilter(filter.value)}
                />
              ))}
            </ScrollView>
            {items.isError && !items.data ? (
              <ErrorBox
                message={t("memory.loadFailed", { msg: (items.error as Error).message })}
                onRetry={() => void items.refetch()}
                retryLabel={t("retry")}
              />
            ) : allItems.length === 0 ? (
              <EmptyState icon={<SparkIcon size={22} color={colors.inkSubtle} />} title={t("memory.empty")} />
            ) : (
              <View style={styles.list}>
                {allItems.map((item) => (
                  <MemoryItemCard key={item.id} item={item} colors={colors} t={t} actions={actions} />
                ))}
              </View>
            )}

            <View style={styles.addRow}>
              <TextInput
                value={newText}
                onChangeText={setNewText}
                placeholder={t("memory.rememberPlaceholder")}
                placeholderTextColor={colors.inkSubtle}
                style={[
                  styles.input,
                  styles.addInput,
                  { borderColor: colors.line, backgroundColor: colors.surface, color: colors.ink },
                ]}
              />
              <AppButton
                label={t("memory.remember")}
                disabled={!newText.trim() || actions.remember.isPending}
                loading={actions.remember.isPending}
                onPress={() => {
                  const text = newText.trim();
                  if (!text) return;
                  actions.remember.mutate(
                    { text, companion },
                    { onSuccess: () => setNewText("") },
                  );
                }}
              />
            </View>
          </>
        )}
      </ScrollView>
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  safe: { flex: 1 },
  content: { padding: spacing.lg, paddingBottom: spacing.xl * 2, gap: spacing.md },
  header: { gap: 4 },
  title: { fontSize: 28, fontWeight: "700" },
  subtitle: { fontSize: 13 },
  companionRow: { gap: spacing.sm, paddingRight: spacing.md },
  companionChip: {
    flexDirection: "row",
    alignItems: "center",
    gap: 6,
    borderWidth: StyleSheet.hairlineWidth,
    borderRadius: radii.pill,
    paddingHorizontal: 10,
    paddingVertical: 6,
  },
  companionDot: { width: 8, height: 8, borderRadius: 4 },
  archivedTag: { fontSize: 10 },
  chip: {
    borderWidth: StyleSheet.hairlineWidth,
    borderRadius: radii.pill,
    paddingHorizontal: 10,
    paddingVertical: 5,
  },
  chipText: { fontSize: 12, fontWeight: "600" },
  filterRow: { gap: spacing.sm, paddingRight: spacing.md },
  list: { gap: spacing.sm },
  itemHeader: { flexDirection: "row", alignItems: "center", gap: spacing.xs, flexWrap: "wrap" },
  metaText: { fontSize: 11 },
  time: { fontSize: 10, marginLeft: "auto" },
  itemText: { fontSize: 13, lineHeight: 20, marginTop: spacing.xs },
  itemFooter: { marginTop: spacing.xs },
  actionRow: { flexDirection: "row", flexWrap: "wrap", gap: spacing.xs, marginTop: spacing.sm },
  candidateWrap: { gap: 0 },
  smallButton: { paddingHorizontal: 9, paddingVertical: 5 },
  digestItem: { fontSize: 13, lineHeight: 19, paddingVertical: spacing.xs },
  emptyText: { fontSize: 12 },
  input: {
    borderWidth: StyleSheet.hairlineWidth,
    borderRadius: radii.md,
    paddingHorizontal: spacing.md,
    paddingVertical: spacing.sm,
    fontSize: 14,
  },
  addRow: { flexDirection: "row", alignItems: "center", gap: spacing.sm, marginTop: spacing.sm },
  addInput: { flex: 1 },
});
