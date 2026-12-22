import { CameraView, useCameraPermissions } from "expo-camera";
import Constants from "expo-constants";
import { Redirect, useLocalSearchParams, useRouter } from "expo-router";
import { useState } from "react";
import {
  Image,
  KeyboardAvoidingView,
  Modal,
  Platform,
  Pressable,
  ScrollView,
  StyleSheet,
  Text,
  View,
} from "react-native";
import { SafeAreaView } from "react-native-safe-area-context";
import { friendlyPairError, pairDevice } from "../src/api/client";
import { KeyIcon, ScanIcon } from "../src/components/icons";
import {
  AppButton,
  Card,
  ErrorBox,
  TextField,
} from "../src/components/ui";
import {
  isValidPairingCode,
  normalizeBaseUrl,
  parsePairingQr,
} from "../src/helpers/pairing";
import { useI18n } from "../src/i18n";
import { useSession } from "../src/session/store";
import { radii, spacing, useThemeColors } from "../src/theme";

function defaultDeviceName(): string {
  const name = Constants.deviceName;
  if (typeof name === "string" && name.trim()) return name.trim().slice(0, 80);
  if (Platform.OS === "ios") return "iPhone";
  if (Platform.OS === "android") return "Android";
  return "Device";
}

export default function PairScreen() {
  const { t } = useI18n();
  const colors = useThemeColors();
  const router = useRouter();
  const params = useLocalSearchParams<{ code?: string }>();
  const token = useSession((state) => state.token);
  const storedBaseUrl = useSession((state) => state.baseUrl);
  const [baseUrl, setBaseUrl] = useState(storedBaseUrl ?? "");
  const [code, setCode] = useState(
    typeof params.code === "string" ? params.code : "",
  );
  const [manualOpen, setManualOpen] = useState(
    () => typeof params.code === "string" && !!params.code,
  );
  const [deviceName, setDeviceName] = useState(defaultDeviceName());
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [scanning, setScanning] = useState(false);
  const [scanned, setScanned] = useState(false);
  const [scanError, setScanError] = useState<string | null>(null);
  const [permission, requestPermission] = useCameraPermissions();

  if (token) return <Redirect href="/" />;

  const pairWith = async (rawBase: string, rawCode: string, name: string) => {
    setError(null);
    const normalized = normalizeBaseUrl(rawBase);
    if (!normalized.ok) {
      setError(
        normalized.reason === "empty"
          ? t("pair.needBaseUrl")
          : t("pair.invalidUrl"),
      );
      setManualOpen(true);
      return;
    }
    const trimmedCode = rawCode.trim();
    if (!trimmedCode) {
      setError(t("pair.needCode"));
      setManualOpen(true);
      return;
    }
    if (!isValidPairingCode(trimmedCode)) {
      setError(t("pair.invalidCode"));
      setManualOpen(true);
      return;
    }
    setBusy(true);
    try {
      const result = await pairDevice(
        normalized.value,
        trimmedCode,
        name.trim() || defaultDeviceName(),
      );
      await useSession.getState().setPairing({
        baseUrl: normalized.value,
        token: result.token,
        device: result.device,
      });
      router.replace("/");
    } catch (err) {
      setError(t("pair.error", { msg: friendlyPairError(err) }));
      setManualOpen(true);
    } finally {
      setBusy(false);
    }
  };

  const submit = () => void pairWith(baseUrl, code, deviceName);

  const closeScanner = () => {
    setScanning(false);
    setScanError(null);
    setScanned(false);
  };

  const openScanner = async () => {
    setScanError(null);
    try {
      if (!permission?.granted) {
        const next = await requestPermission();
        if (!next.granted) {
          setScanError(t("pair.scanPermissionBody"));
          return;
        }
      }
      setScanned(false);
      setScanning(true);
    } catch {
      setScanError(t("pair.scanPermissionBody"));
    }
  };

  const onBarcodeScanned = (result: { data: string }) => {
    if (scanned) return;
    setScanned(true);
    const parsed = parsePairingQr(result.data);
    if (!parsed) {
      setScanError(t("pair.invalidQr"));
      return;
    }
    setBaseUrl(parsed.baseUrl);
    setCode(parsed.code);
    setScanError(null);
    setScanning(false);
    setError(null);
    // 扫到配对链接就直接完成配对，不再让用户手动点一次
    void pairWith(parsed.baseUrl, parsed.code, deviceName);
  };

  return (
    <SafeAreaView
      style={[styles.safe, { backgroundColor: colors.canvas }]}
      edges={["top", "bottom", "left", "right"]}
    >
      <KeyboardAvoidingView
        style={{ flex: 1 }}
        behavior={Platform.OS === "ios" ? "padding" : undefined}
      >
        <ScrollView
          contentContainerStyle={styles.scroll}
          keyboardShouldPersistTaps="handled"
        >
          <View style={styles.header}>
            <Image
              source={require("../assets/images/icon.png")}
              style={styles.logo}
              accessibilityLabel="Amy"
            />
            <Text style={[styles.brand, { color: colors.ink }]}>
              {t("appName")}
            </Text>
            <Text style={[styles.tagline, { color: colors.inkSubtle }]}>
              {t("pair.title")}
            </Text>
          </View>

          <Card style={styles.card}>
            <Text style={[styles.subtitle, { color: colors.inkMuted }]}>
              {t("pair.subtitle")}
            </Text>
            <View style={styles.scanRow}>
              <AppButton
                label={busy ? t("pair.pairing") : t("pair.scanButton")}
                icon={<ScanIcon size={18} color={colors.inkInverse} />}
                onPress={() => void openScanner()}
                loading={busy}
                disabled={busy}
                style={{ flex: 1 }}
              />
            </View>
            <Text style={[styles.hint, { color: colors.inkSubtle }]}>
              {t("pair.scanHint")}
            </Text>
            {scanError ? (
              <Text style={{ color: colors.danger, fontSize: 12 }}>
                {scanError}
              </Text>
            ) : null}

            {error ? (
              <View style={{ marginTop: spacing.xs }}>
                <ErrorBox message={error} />
              </View>
            ) : null}

            {!manualOpen ? (
              <Pressable
                onPress={() => setManualOpen(true)}
                style={styles.manualToggle}
                accessibilityRole="button"
              >
                <KeyIcon size={13} color={colors.accentInk} />
                <Text style={{ color: colors.accentInk, fontSize: 12 }}>
                  {t("pair.manualToggle")}
                </Text>
              </Pressable>
            ) : (
              <>
                <View
                  style={[styles.divider, { backgroundColor: colors.line }]}
                />
                <TextField
                  label={t("pair.serverLabel")}
                  value={baseUrl}
                  onChangeText={setBaseUrl}
                  placeholder={t("pair.serverPlaceholder")}
                  autoCapitalize="none"
                  autoCorrect={false}
                  keyboardType="url"
                  inputMode="url"
                />
                <TextField
                  label={t("pair.codeLabel")}
                  value={code}
                  onChangeText={setCode}
                  placeholder={t("pair.codePlaceholder")}
                  autoCapitalize="characters"
                  autoCorrect={false}
                  autoComplete="one-time-code"
                  style={{ marginTop: spacing.sm }}
                />
                <TextField
                  label={t("pair.deviceNameLabel")}
                  value={deviceName}
                  onChangeText={setDeviceName}
                  placeholder={defaultDeviceName()}
                  maxLength={80}
                  style={{ marginTop: spacing.sm }}
                />
                <Text style={[styles.hint, { color: colors.inkSubtle }]}>
                  {t("pair.expiredHint")}
                </Text>
                <AppButton
                  label={busy ? t("pair.pairing") : t("pair.pairButton")}
                  onPress={submit}
                  loading={busy}
                  disabled={busy}
                  style={{ marginTop: spacing.md }}
                />
              </>
            )}
          </Card>
        </ScrollView>
      </KeyboardAvoidingView>

      <Modal
        visible={scanning}
        animationType="slide"
        presentationStyle="fullScreen"
        onRequestClose={closeScanner}
      >
        <View style={styles.scanContainer}>
          {permission?.granted ? (
            <CameraView
              style={StyleSheet.absoluteFill}
              facing="back"
              barcodeScannerSettings={{ barcodeTypes: ["qr"] }}
              onBarcodeScanned={scanned ? undefined : onBarcodeScanned}
            />
          ) : (
            <View style={styles.scanCenter}>
              <Text style={styles.scanTitle}>
                {t("pair.scanPermissionTitle")}
              </Text>
              <Text style={styles.scanHint}>
                {t("pair.scanPermissionBody")}
              </Text>
              <AppButton
                label={t("pair.scanPermissionButton")}
                icon={<ScanIcon size={16} color={colors.inkInverse} />}
                onPress={() => void requestPermission()}
              />
            </View>
          )}

          {permission?.granted ? (
            <View pointerEvents="none" style={styles.viewfinder}>
              <View style={[styles.corner, styles.cornerTL]} />
              <View style={[styles.corner, styles.cornerTR]} />
              <View style={[styles.corner, styles.cornerBL]} />
              <View style={[styles.corner, styles.cornerBR]} />
            </View>
          ) : null}

          <SafeAreaView style={styles.scanOverlay} edges={["top", "bottom"]}>
            <Text style={styles.scanTitle}>{t("pair.scanTitle")}</Text>
            {scanError ? (
              <Text style={styles.scanError}>{scanError}</Text>
            ) : null}
            <View style={styles.scanActions}>
              {scanError && scanError === t("pair.invalidQr") ? (
                <Pressable
                  onPress={() => {
                    setScanError(null);
                    setScanned(false);
                  }}
                  style={styles.scanButton}
                >
                  <Text style={styles.scanButtonText}>
                    {t("pair.scanAgain")}
                  </Text>
                </Pressable>
              ) : null}
              <Pressable onPress={closeScanner} style={styles.scanButton}>
                <Text style={styles.scanButtonText}>{t("close")}</Text>
              </Pressable>
            </View>
          </SafeAreaView>
        </View>
      </Modal>
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  safe: { flex: 1 },
  scroll: {
    flexGrow: 1,
    justifyContent: "center",
    paddingHorizontal: spacing.lg,
    paddingVertical: spacing.xl,
    maxWidth: 460,
    width: "100%",
    alignSelf: "center",
  },
  header: { alignItems: "center", marginBottom: spacing.lg },
  logo: { width: 72, height: 72, borderRadius: radii.lg },
  brand: {
    fontSize: 26,
    fontWeight: "700",
    marginTop: spacing.sm,
    letterSpacing: 0.5,
  },
  tagline: { fontSize: 13, marginTop: 2 },
  card: { gap: spacing.xs, padding: spacing.lg },
  subtitle: { fontSize: 12, lineHeight: 18 },
  scanRow: { flexDirection: "row", marginTop: spacing.xs },
  manualToggle: {
    alignSelf: "center",
    flexDirection: "row",
    alignItems: "center",
    gap: 6,
    paddingVertical: 10,
    paddingHorizontal: 12,
  },
  hint: { fontSize: 11, lineHeight: 16 },
  divider: { height: StyleSheet.hairlineWidth, marginVertical: spacing.sm },
  scanContainer: { flex: 1, backgroundColor: "#000" },
  scanCenter: {
    flex: 1,
    alignItems: "center",
    justifyContent: "center",
    padding: 24,
    gap: 12,
    backgroundColor: "#111",
  },
  scanOverlay: {
    position: "absolute",
    top: 0,
    left: 0,
    right: 0,
    bottom: 0,
    justifyContent: "space-between",
    padding: 20,
  },
  scanTitle: {
    color: "#fff",
    fontSize: 16,
    fontWeight: "600",
    textAlign: "center",
  },
  scanHint: { color: "#d0d4dc", fontSize: 13, textAlign: "center" },
  scanError: {
    color: "#ffb4ab",
    fontSize: 13,
    textAlign: "center",
    backgroundColor: "rgba(0,0,0,0.65)",
    padding: 8,
    borderRadius: radii.sm,
  },
  viewfinder: {
    position: "absolute",
    top: "50%",
    left: "50%",
    width: 230,
    height: 230,
    marginTop: -115,
    marginLeft: -115,
  },
  corner: {
    position: "absolute",
    width: 34,
    height: 34,
    borderColor: "#fff",
  },
  cornerTL: {
    top: 0,
    left: 0,
    borderTopWidth: 3,
    borderLeftWidth: 3,
    borderTopLeftRadius: 14,
  },
  cornerTR: {
    top: 0,
    right: 0,
    borderTopWidth: 3,
    borderRightWidth: 3,
    borderTopRightRadius: 14,
  },
  cornerBL: {
    bottom: 0,
    left: 0,
    borderBottomWidth: 3,
    borderLeftWidth: 3,
    borderBottomLeftRadius: 14,
  },
  cornerBR: {
    bottom: 0,
    right: 0,
    borderBottomWidth: 3,
    borderRightWidth: 3,
    borderBottomRightRadius: 14,
  },
  scanActions: { flexDirection: "row", justifyContent: "center", gap: 12 },
  scanButton: {
    backgroundColor: "rgba(0,0,0,0.7)",
    paddingHorizontal: 16,
    paddingVertical: 10,
    borderRadius: radii.pill,
  },
  scanButtonText: { color: "#fff", fontSize: 13, fontWeight: "600" },
});
