import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { personalAPI, type MemoryCard } from "../../api/personal";
import { useToast } from "../../hooks/useToast";
import { useI18n } from "../../i18n/context";
import {
  clearDeviceIdentity,
  createDeviceIdentity,
  decryptVaultItem,
  encryptVaultItem,
  exportVaultRecoveryKey,
  generateVaultKey,
  importVaultRecoveryKey,
  loadDeviceIdentity,
  newVaultItemId,
  nextVaultKeyVersion,
  saveDeviceIdentity,
  unwrapVaultKey,
  wrapVaultKeyForDevice,
  type E2eeDevice,
  type StoredDeviceIdentity,
} from "../../utils/e2eeVault";
import { Panel, StatusBadge } from "../ui";

const WRAP_ALG = "ECDH-P256+HKDF-SHA256+A256GCM" as const;

export function E2eeVaultPanel() {
  const { t } = useI18n();
  const { toast } = useToast();
  const queryClient = useQueryClient();
  const [identity, setIdentity] = useState<StoredDeviceIdentity | null>(() =>
    loadDeviceIdentity(),
  );
  const [vaultKey, setVaultKey] = useState<CryptoKey | null>(null);
  const [recoveryInput, setRecoveryInput] = useState("");
  const [recoveryCode, setRecoveryCode] = useState<string | null>(null);
  const [newText, setNewText] = useState("");
  const [items, setItems] = useState<
    Record<string, { id: string; text: string; seq: number }>
  >({});
  const [decryptFailures, setDecryptFailures] = useState(0);
  const [confirmMigrateId, setConfirmMigrateId] = useState<string | null>(null);
  const [confirmBulkCount, setConfirmBulkCount] = useState<number | null>(null);
  const [migrateAllProgress, setMigrateAllProgress] = useState<{
    done: number;
    total: number;
  } | null>(null);
  const [error, setError] = useState("");

  const devicesQuery = useQuery({
    queryKey: ["personal", "e2ee", "devices"],
    queryFn: personalAPI.e2eeListDevices,
  });
  const syncQuery = useQuery({
    queryKey: ["personal", "e2ee", "items"],
    queryFn: () => personalAPI.e2eeSyncAll(500),
    enabled: Boolean(vaultKey),
  });
  const migrationItemsQuery = useQuery({
    queryKey: ["personal", "memory", "items", "e2ee-migration"],
    queryFn: () => personalAPI.memoryItems({ status: "active", limit: 200 }),
    enabled: Boolean(vaultKey),
  });

  // 已有设备包裹时用本设备私钥自动解包保险库密钥。
  useEffect(() => {
    if (vaultKey || !identity?.deviceId || !devicesQuery.data) return;
    const me = devicesQuery.data.items.find((d) => d.id === identity.deviceId);
    if (!me || me.status !== "active" || !me.wrapped_keys.length) return;
    let cancelled = false;
    void (async () => {
      try {
        const wrap = [...me.wrapped_keys].sort(
          (a, b) => b.key_version - a.key_version,
        )[0];
        if (!wrap) return;
        const key = await unwrapVaultKey(wrap.wrapped_key, identity.privateJwk);
        if (!cancelled) setVaultKey(key);
      } catch {
        if (!cancelled) setError(t("e2ee.unlockFailed"));
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [identity, devicesQuery.data, vaultKey, t]);

  // 本地解密保险库条目；明文只保存在内存态。
  useEffect(() => {
    let cancelled = false;
    void (async () => {
      if (!vaultKey || !syncQuery.data) {
        await Promise.resolve();
        if (!cancelled) {
          setItems({});
          setDecryptFailures(0);
        }
        return;
      }
      const next: Record<string, { id: string; text: string; seq: number }> = {};
      let failed = 0;
      for (const item of syncQuery.data) {
        if (item.deleted) continue;
        try {
          const payload = await decryptVaultItem(vaultKey, item);
          const text = typeof payload.text === "string" ? payload.text : "";
          if (text) next[item.item_id] = { id: item.item_id, text, seq: item.seq };
        } catch {
          failed += 1;
        }
      }
      if (!cancelled) {
        setItems(next);
        setDecryptFailures(failed);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [vaultKey, syncQuery.data]);

  const invalidateAll = () => {
    void queryClient.invalidateQueries({ queryKey: ["personal", "e2ee"] });
  };

  const initVault = useMutation({
    mutationFn: async () => {
      const identity0 = await createDeviceIdentity("This device");
      const device = await personalAPI.e2eeRegisterDevice({
        label: identity0.label,
        algorithm: "ECDH-P256",
        public_key_jwk: identity0.publicJwk,
      });
      const saved = { ...identity0, deviceId: device.id };
      saveDeviceIdentity(saved);
      const key = await generateVaultKey();
      const wrapped = await wrapVaultKeyForDevice(key, saved.publicJwk);
      await personalAPI.e2eePutWrap(device.id, {
        key_version: 1,
        algorithm: WRAP_ALG,
        wrapped_key: wrapped,
      });
      return { saved, key };
    },
    onSuccess: ({ saved, key }) => {
      setIdentity(saved);
      setVaultKey(key);
      setError("");
      toast(t("e2ee.initDone"), "success");
      invalidateAll();
    },
    onError: (err: Error) => {
      setError(err.message);
      toast(t("e2ee.initFailed", { msg: err.message }), "error");
    },
  });

  const joinDevice = useMutation({
    mutationFn: async () => {
      const identity0 = await createDeviceIdentity("New device");
      const device = await personalAPI.e2eeRegisterDevice({
        label: identity0.label,
        algorithm: "ECDH-P256",
        public_key_jwk: identity0.publicJwk,
      });
      const saved = { ...identity0, deviceId: device.id };
      saveDeviceIdentity(saved);
      return saved;
    },
    onSuccess: (saved) => {
      setIdentity(saved);
      setError("");
      toast(t("e2ee.joinDone"), "success");
      invalidateAll();
    },
    onError: (err: Error) => {
      setError(err.message);
      toast(t("e2ee.joinFailed", { msg: err.message }), "error");
    },
  });

  const unlockWithRecovery = useMutation({
    mutationFn: async () => {
      const key = await importVaultRecoveryKey(recoveryInput);
      const keyList = await personalAPI.e2eeListDevices();
      for (const device of keyList.items) {
        if (device.status !== "active" || device.wrapped_keys.length > 0) continue;
        const wrapped = await wrapVaultKeyForDevice(key, device.public_key_jwk);
        await personalAPI.e2eePutWrap(device.id, {
          key_version: 1,
          algorithm: WRAP_ALG,
          wrapped_key: wrapped,
        });
      }
      return key;
    },
    onSuccess: (key) => {
      setVaultKey(key);
      setRecoveryInput("");
      setError("");
      toast(t("e2ee.unlockDone"), "success");
      invalidateAll();
    },
    onError: (err: Error) => {
      setError(err.message);
      toast(t("e2ee.unlockFailedToast", { msg: err.message }), "error");
    },
  });

  const addItem = useMutation({
    mutationFn: async () => {
      if (!vaultKey) throw new Error(t("e2ee.locked"));
      const text = newText.trim();
      if (!text) throw new Error(t("e2ee.vaultPlaceholder"));
      const itemId = newVaultItemId();
      const encrypted = await encryptVaultItem(vaultKey, { text }, 1);
      await personalAPI.e2eePutMemoryItem(itemId, {
        key_version: encrypted.key_version,
        alg: "AES-256-GCM",
        nonce: encrypted.nonce,
        ciphertext: encrypted.ciphertext,
      });
    },
    onSuccess: () => {
      setNewText("");
      toast(t("e2ee.addDone"), "success");
      invalidateAll();
    },
    onError: (err: Error) => toast(t("e2ee.addFailed", { msg: err.message }), "error"),
  });

  const deleteItem = useMutation({
    mutationFn: (itemId: string) => personalAPI.e2eeDeleteMemoryItem(itemId),
    onSuccess: () => {
      toast(t("e2ee.deleteDone"), "success");
      invalidateAll();
    },
    onError: (err: Error) =>
      toast(t("e2ee.deleteFailed", { msg: err.message }), "error"),
  });

  const rotateVault = useMutation({
    mutationFn: async () => {
      const oldKey = vaultKey;
      if (!oldKey) throw new Error(t("e2ee.locked"));
      const allItems = await personalAPI.e2eeSyncAll(500);
      const devices = await personalAPI.e2eeListDevices();
      const activeDevices = devices.items.filter((d) => d.status === "active");
      if (activeDevices.length === 0) throw new Error(t("e2ee.noDevices"));
      const nextVersion = nextVaultKeyVersion(activeDevices, allItems);
      const newKey = await generateVaultKey();
      const prepared: {
        id: string;
        text: string;
        oldVersion: number;
        enc: Awaited<ReturnType<typeof encryptVaultItem>>;
      }[] = [];
      for (const item of allItems) {
        if (item.deleted) continue;
        const payload = await decryptVaultItem(oldKey, item);
        const text = typeof payload.text === "string" ? payload.text : "";
        if (!text) continue;
        const enc = await encryptVaultItem(newKey, { text }, nextVersion);
        prepared.push({ id: item.item_id, text, oldVersion: item.key_version, enc });
      }
      const uploadedDevices: string[] = [];
      const updatedItems: { id: string; text: string; oldVersion: number }[] = [];
      const oldWraps = activeDevices.map((device) => ({
        id: device.id,
        versions: device.wrapped_keys
          .map((wrap) => wrap.key_version)
          .filter((version) => version !== nextVersion),
      }));
      try {
        for (const device of activeDevices) {
          const wrapped = await wrapVaultKeyForDevice(newKey, device.public_key_jwk);
          await personalAPI.e2eePutWrap(device.id, {
            key_version: nextVersion,
            algorithm: WRAP_ALG,
            wrapped_key: wrapped,
          });
          uploadedDevices.push(device.id);
        }
        for (const item of prepared) {
          await personalAPI.e2eePutMemoryItem(item.id, {
            key_version: item.enc.key_version,
            alg: "AES-256-GCM",
            nonce: item.enc.nonce,
            ciphertext: item.enc.ciphertext,
          });
          updatedItems.push({
            id: item.id,
            text: item.text,
            oldVersion: item.oldVersion,
          });
        }
      } catch (err) {
        for (const item of updatedItems) {
          try {
            const oldEnc = await encryptVaultItem(
              oldKey,
              { text: item.text },
              item.oldVersion,
            );
            await personalAPI.e2eePutMemoryItem(item.id, {
              key_version: item.oldVersion,
              alg: "AES-256-GCM",
              nonce: oldEnc.nonce,
              ciphertext: oldEnc.ciphertext,
            });
          } catch {
            // 回滚尽力而为；失败时保留混合版本由用户重试/排查
          }
        }
        for (const deviceId of uploadedDevices) {
          try {
            await personalAPI.e2eeDeleteWrap(deviceId, nextVersion);
          } catch {
            // ignore rollback cleanup failures
          }
        }
        throw err;
      }
      for (const item of oldWraps) {
        for (const version of item.versions) {
          try {
            await personalAPI.e2eeDeleteWrap(item.id, version);
          } catch {
            // 旧包裹清理失败不影响新版本解密
          }
        }
      }
      return { key: newKey, version: nextVersion, count: prepared.length };
    },
    onSuccess: ({ key, version, count }) => {
      setVaultKey(key);
      setRecoveryCode(null);
      toast(t("e2ee.rotateDone", { n: count, version }), "success");
      invalidateAll();
    },
    onError: (err: Error) =>
      toast(t("e2ee.rotateFailed", { msg: err.message }), "error"),
  });

  const migrateOnePlaintext = async (
    item: MemoryCard,
    key: CryptoKey,
    keyVersion: number,
  ) => {
    const vaultItemId = `mig-${item.id}`.slice(0, 64);
    const enc = await encryptVaultItem(
      key,
      {
        text: item.text,
        memory_type: item.memory_type,
        space: item.space,
        summary: item.summary,
        source_memory_id: item.id,
        migrated_from: "plaintext",
      },
      keyVersion,
    );
    await personalAPI.e2eePutMemoryItem(vaultItemId, {
      key_version: enc.key_version,
      alg: "AES-256-GCM",
      nonce: enc.nonce,
      ciphertext: enc.ciphertext,
    });
    return personalAPI.e2eeMigratePlaintext({
      source_memory_id: item.id,
      vault_item_id: vaultItemId,
      confirm: true,
    });
  };
  const currentVaultKeyVersion = () => {
    const versions = (devicesQuery.data?.items ?? []).flatMap((d) =>
      d.wrapped_keys.map((w) => w.key_version),
    );
    return Math.max(1, ...versions);
  };
  const invalidateAfterMigration = () => {
    invalidateAll();
    void queryClient.invalidateQueries({ queryKey: ["personal", "memory"] });
    void queryClient.invalidateQueries({ queryKey: ["personal", "memory-home"] });
  };

  const migratePlaintext = useMutation({
    mutationFn: async (item: MemoryCard) => {
      if (!vaultKey) throw new Error(t("e2ee.locked"));
      return migrateOnePlaintext(item, vaultKey, currentVaultKeyVersion());
    },
    onSuccess: () => {
      setConfirmMigrateId(null);
      toast(t("e2ee.migrateDone"), "success");
      invalidateAfterMigration();
    },
    onError: (err: Error) =>
      toast(t("e2ee.migrateFailed", { msg: err.message }), "error"),
  });

  const migrateAllPlaintext = useMutation({
    mutationFn: async (items: MemoryCard[]) => {
      if (!vaultKey) throw new Error(t("e2ee.locked"));
      const keyVersion = currentVaultKeyVersion();
      let done = 0;
      setMigrateAllProgress({ done, total: items.length });
      for (const item of items) {
        setMigrateAllProgress({ done, total: items.length });
        try {
          await migrateOnePlaintext(item, vaultKey, keyVersion);
          done += 1;
        } catch (err) {
          // 遇到失败立刻停下：前面已成功的已擦除明文，剩余项留在服务端明文列表里等重试，
          // 不把「全部迁移成功」的错误结论报给用户。
          return {
            done,
            remaining: items.length - done,
            error: err instanceof Error ? err.message : String(err),
          };
        }
      }
      return { done, remaining: 0, error: "" };
    },
    onSuccess: ({ done, remaining, error: failure }) => {
      setConfirmBulkCount(null);
      setMigrateAllProgress(null);
      if (remaining > 0) {
        toast(
          t("e2ee.migrateAllPartial", {
            done,
            remaining,
            msg: failure || t("e2ee.actionFailed", { msg: "" }),
          }),
          "error",
        );
      } else {
        toast(t("e2ee.migrateAllDone", { n: done }), "success");
      }
      invalidateAfterMigration();
    },
    onError: (err: Error) => {
      setMigrateAllProgress(null);
      toast(t("e2ee.migrateFailed", { msg: err.message }), "error");
    },
  });

  const migrationItems = migrationItemsQuery.data?.items ?? [];
  // 用「确认时的条数」绑定二次确认：列表增减（迁移成功/出现新明文）自动失效，无需 effect 里 setState。
  const confirmingBulkMigration =
    migrationItems.length > 0 && confirmBulkCount === migrationItems.length;

  const revokeDevice = useMutation({
    mutationFn: (deviceId: string) => personalAPI.e2eeRevokeDevice(deviceId),
    onSuccess: () => {
      toast(t("e2ee.revokeDone"), "success");
      invalidateAll();
    },
    onError: (err: Error) =>
      toast(t("e2ee.actionFailed", { msg: err.message }), "error"),
  });

  const devices = devicesQuery.data?.items ?? [];
  const sortedItems = Object.values(items).sort((a, b) => b.seq - a.seq);

  const revealRecovery = async () => {
    if (!vaultKey) return;
    if (recoveryCode) {
      setRecoveryCode(null);
      return;
    }
    try {
      setRecoveryCode(await exportVaultRecoveryKey(vaultKey));
    } catch (err) {
      toast(
        t("e2ee.actionFailed", { msg: err instanceof Error ? err.message : "error" }),
        "error",
      );
    }
  };

  const copyRecovery = async () => {
    if (!recoveryCode) return;
    try {
      await navigator.clipboard.writeText(recoveryCode);
      toast(t("e2ee.recoveryCopied"), "success");
    } catch {
      toast(t("e2ee.copyFailed"), "error");
    }
  };

  const forgetDevice = () => {
    clearDeviceIdentity();
    setIdentity(null);
    setVaultKey(null);
    setRecoveryCode(null);
    setItems({});
  };

  return (
    <Panel title={t("e2ee.title")} description={t("e2ee.desc")}>
      <div className="space-y-3 px-4 py-3 text-[11px]">
        <div className="flex flex-wrap items-center gap-2">
          <StatusBadge tone={vaultKey ? "success" : "neutral"} dot>
            {vaultKey
              ? t("e2ee.unlocked")
              : identity?.deviceId
                ? t("e2ee.locked")
                : t("e2ee.uninitialized")}
          </StatusBadge>
          {identity?.deviceId && (
            <span className="font-mono text-[10px] text-ink-subtle">
              {t("e2ee.thisDevice")}: {identity.deviceId.slice(0, 8)}
            </span>
          )}
          {vaultKey && (
            <button
              type="button"
              className="a-btn a-btn-outline !px-2 !py-0.5 text-[10px]"
              onClick={() => {
                void revealRecovery();
              }}
            >
              {recoveryCode ? t("e2ee.recoveryHide") : t("e2ee.recoveryReveal")}
            </button>
          )}
          {identity && (
            <button
              type="button"
              className="a-btn a-btn-outline ml-auto !px-2 !py-0.5 text-[10px]"
              onClick={forgetDevice}
            >
              {t("e2ee.forgetLocal")}
            </button>
          )}
        </div>

        {recoveryCode && (
          <div className="space-y-1 rounded-[--radius-sm] border border-warning/40 bg-surface-sunken px-2 py-1.5">
            <p className="text-ink-muted">{t("e2ee.recoveryHint")}</p>
            <code className="block break-all font-mono text-[10px] text-ink">
              {recoveryCode}
            </code>
            <button
              type="button"
              className="a-btn a-btn-outline !px-2 !py-0.5 text-[10px]"
              onClick={() => {
                void copyRecovery();
              }}
            >
              {t("e2ee.copyRecovery")}
            </button>
          </div>
        )}

        {error && <p className="text-danger">{error}</p>}

        {!identity && (
          <div className="flex flex-wrap gap-2">
            <button
              type="button"
              className="a-btn a-btn-primary !px-2 !py-0.5 text-[10px]"
              disabled={initVault.isPending}
              onClick={() => initVault.mutate()}
            >
              {t("e2ee.initButton")}
            </button>
            <button
              type="button"
              className="a-btn a-btn-outline !px-2 !py-0.5 text-[10px]"
              disabled={joinDevice.isPending}
              onClick={() => joinDevice.mutate()}
            >
              {t("e2ee.joinButton")}
            </button>
          </div>
        )}

        {identity && !vaultKey && (
          <div className="space-y-1.5 rounded-[--radius-sm] bg-surface-sunken px-2 py-1.5">
            <p className="text-ink-muted">{t("e2ee.unlockHint")}</p>
            <input
              className="a-input w-full font-mono text-[11px]"
              value={recoveryInput}
              onChange={(event) => setRecoveryInput(event.target.value)}
              placeholder={t("e2ee.recoveryPlaceholder")}
              maxLength={128}
            />
            <button
              type="button"
              className="a-btn a-btn-primary !px-2 !py-0.5 text-[10px]"
              disabled={unlockWithRecovery.isPending || !recoveryInput.trim()}
              onClick={() => unlockWithRecovery.mutate()}
            >
              {t("e2ee.unlockButton")}
            </button>
          </div>
        )}

        {vaultKey && (
          <>
            {migrationItems.length > 0 && (
              <div
                data-testid="e2ee-plaintext-warning"
                className="flex flex-wrap items-center gap-2 rounded-[--radius-sm] border border-warning-border bg-warning-soft px-2 py-1.5 text-ink"
              >
                <p className="min-w-0 flex-1">
                  {t("e2ee.plaintextRemaining", { n: migrationItems.length })}
                </p>
                {migrateAllPlaintext.isPending && migrateAllProgress && (
                  <span className="text-[10px] text-ink-subtle tnum">
                    {t("e2ee.migrateAllProgress", {
                      done: migrateAllProgress.done,
                      total: migrateAllProgress.total,
                    })}
                  </span>
                )}
                <button
                  type="button"
                  className="a-btn a-btn-primary !px-2 !py-0.5 text-[10px]"
                  disabled={migrateAllPlaintext.isPending}
                  onClick={() => {
                    if (confirmingBulkMigration) {
                      migrateAllPlaintext.mutate(migrationItems);
                    } else {
                      setConfirmBulkCount(migrationItems.length);
                    }
                  }}
                >
                  {confirmingBulkMigration
                    ? t("e2ee.migrateAllConfirm", { n: migrationItems.length })
                    : t("e2ee.migrateAllButton")}
                </button>
                {confirmingBulkMigration && !migrateAllPlaintext.isPending && (
                  <button
                    type="button"
                    className="a-btn a-btn-ghost !px-2 !py-0.5 text-[10px]"
                    onClick={() => setConfirmBulkCount(null)}
                  >
                    {t("common.cancel")}
                  </button>
                )}
              </div>
            )}
            <p className="text-ink-subtle">{t("e2ee.ephemeralHint")}</p>
            <p className="text-ink-subtle">{t("e2ee.localKeyHint")}</p>
            <div className="flex flex-wrap items-center gap-2 rounded-[--radius-sm] bg-surface-sunken px-2 py-1.5">
              <p className="min-w-0 flex-1 text-ink-subtle">{t("e2ee.rotateHint")}</p>
              <button
                type="button"
                className="a-btn a-btn-outline !px-2 !py-0.5 text-[10px]"
                disabled={rotateVault.isPending}
                onClick={() => rotateVault.mutate()}
              >
                {t("e2ee.rotateButton")}
              </button>
            </div>
            <div className="space-y-1.5 rounded-[--radius-sm] bg-surface-sunken px-2 py-1.5">
              <p className="font-medium text-ink-muted">{t("e2ee.vaultTitle")}</p>
              {decryptFailures > 0 && (
                <p className="text-warning">
                  {t("e2ee.decryptFailures", { n: decryptFailures })}
                </p>
              )}
              <div className="flex gap-2">
                <input
                  className="a-input flex-1 text-[11px]"
                  value={newText}
                  onChange={(event) => setNewText(event.target.value)}
                  placeholder={t("e2ee.vaultPlaceholder")}
                  maxLength={2000}
                />
                <button
                  type="button"
                  className="a-btn a-btn-primary !px-2 !py-0.5 text-[10px]"
                  disabled={addItem.isPending || !newText.trim()}
                  onClick={() => addItem.mutate()}
                >
                  {t("e2ee.add")}
                </button>
              </div>
              {sortedItems.length === 0 ? (
                <p className="text-ink-subtle">{t("e2ee.vaultEmpty")}</p>
              ) : (
                <ul className="space-y-1">
                  {sortedItems.map((item) => (
                    <li
                      key={item.id}
                      className="flex items-start gap-2 rounded-[--radius-sm] bg-surface px-2 py-1"
                    >
                      <span className="min-w-0 flex-1 whitespace-pre-wrap break-words text-ink">
                        {item.text}
                      </span>
                      <button
                        type="button"
                        className="a-btn a-btn-outline !px-2 !py-0.5 text-[10px]"
                        disabled={deleteItem.isPending}
                        onClick={() => deleteItem.mutate(item.id)}
                      >
                        {t("e2ee.delete")}
                      </button>
                    </li>
                  ))}
                </ul>
              )}
            </div>

            <div className="space-y-1.5 rounded-[--radius-sm] bg-surface-sunken px-2 py-1.5">
              <p className="font-medium text-ink-muted">{t("e2ee.migrateTitle")}</p>
              <p className="text-ink-subtle">{t("e2ee.migrateHint")}</p>
              {migrationItemsQuery.error && (
                <p className="text-danger">
                  {t("e2ee.actionFailed", {
                    msg: (migrationItemsQuery.error as Error).message,
                  })}
                </p>
              )}
              {migrationItems.length === 0 ? (
                <p className="text-ink-subtle">{t("e2ee.migrateEmpty")}</p>
              ) : (
                <ul className="space-y-1">
                  {migrationItems.map((item) => (
                    <li
                      key={item.id}
                      className="flex items-start gap-2 rounded-[--radius-sm] bg-surface px-2 py-1"
                    >
                      <span className="min-w-0 flex-1 whitespace-pre-wrap break-words text-ink">
                        {item.text}
                      </span>
                      <button
                        type="button"
                        className="a-btn a-btn-outline !px-2 !py-0.5 text-[10px]"
                        disabled={
                          migratePlaintext.isPending ||
                          migrateAllPlaintext.isPending
                        }
                        onClick={() => {
                          if (confirmMigrateId === item.id) {
                            migratePlaintext.mutate(item);
                          } else {
                            setConfirmMigrateId(item.id);
                          }
                        }}
                      >
                        {confirmMigrateId === item.id
                          ? t("e2ee.migrateConfirm")
                          : t("e2ee.migrateButton")}
                      </button>
                    </li>
                  ))}
                </ul>
              )}
            </div>

            <div className="space-y-1.5 rounded-[--radius-sm] bg-surface-sunken px-2 py-1.5">
              <p className="font-medium text-ink-muted">{t("e2ee.devicesTitle")}</p>
              {devicesQuery.error && (
                <p className="text-danger">
                  {t("e2ee.actionFailed", {
                    msg: (devicesQuery.error as Error).message,
                  })}
                </p>
              )}
              {devices.length === 0 ? (
                <p className="text-ink-subtle">{t("e2ee.noDevices")}</p>
              ) : (
                <ul className="space-y-1">
                  {devices.map((device: E2eeDevice) => (
                    <li
                      key={device.id}
                      className="flex flex-wrap items-center gap-2 rounded-[--radius-sm] bg-surface px-2 py-1"
                    >
                      <span className="font-medium text-ink">
                        {device.label || device.id.slice(0, 8)}
                      </span>
                      {device.id === identity?.deviceId && (
                        <span className="text-[10px] text-ink-subtle">
                          {t("e2ee.thisDevice")}
                        </span>
                      )}
                      <StatusBadge
                        tone={device.status === "active" ? "success" : "neutral"}
                      >
                        {t(
                          device.status === "active"
                            ? "e2ee.deviceActive"
                            : "e2ee.deviceRevoked",
                        )}
                      </StatusBadge>
                      <span className="text-[10px] text-ink-subtle">
                        {t("e2ee.wrapsCount", {
                          n: device.wrapped_keys.length,
                        })}
                      </span>
                      {device.status === "active" &&
                        device.id !== identity?.deviceId && (
                          <button
                            type="button"
                            className="a-btn a-btn-outline ml-auto !px-2 !py-0.5 text-[10px]"
                            disabled={revokeDevice.isPending}
                            onClick={() => revokeDevice.mutate(device.id)}
                          >
                            {t("e2ee.revoke")}
                          </button>
                        )}
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </>
        )}
      </div>
    </Panel>
  );
}
