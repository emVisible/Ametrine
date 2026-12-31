import { afterEach, describe, expect, it, vi } from "vitest";
import {
  clearDeviceIdentity,
  createDeviceIdentity,
  decryptVaultItem,
  encryptVaultItem,
  exportVaultRecoveryKey,
  generateVaultKey,
  importVaultRecoveryKey,
  loadDeviceIdentity,
  loadEphemeralE2eeMemory,
  nextVaultKeyVersion,
  saveDeviceIdentity,
  unwrapVaultKey,
  wrapVaultKeyForDevice,
} from "./e2eeVault";

const storage = new Map<string, string>();
vi.stubGlobal("localStorage", {
  getItem: (k: string) => storage.get(k) ?? null,
  setItem: (k: string, v: string) => void storage.set(k, String(v)),
  removeItem: (k: string) => void storage.delete(k),
  clear: () => storage.clear(),
  key: () => null,
  length: 0,
});

const originalFetch = globalThis.fetch;
afterEach(() => {
  vi.stubGlobal("fetch", originalFetch);
});

describe("E2EE vault cryptography", () => {
  it("round-trips recovery key, device wraps and encrypted items", async () => {
    const vault = await generateVaultKey();
    const recovery = await exportVaultRecoveryKey(vault);
    const vault2 = await importVaultRecoveryKey(recovery);
    expect(recovery.length).toBeGreaterThanOrEqual(42);

    const deviceA = await createDeviceIdentity("A");
    const deviceB = await createDeviceIdentity("B");
    expect(deviceA.publicJwk).not.toHaveProperty("d");
    expect(deviceA.privateJwk).toHaveProperty("d");

    const wrapA = await wrapVaultKeyForDevice(vault, deviceA.publicJwk);
    const wrapB = await wrapVaultKeyForDevice(vault, deviceB.publicJwk);
    expect(wrapA).not.toBe(wrapB);
    const unwrappedA = await unwrapVaultKey(wrapA, deviceA.privateJwk);
    const unwrappedB = await unwrapVaultKey(wrapB, deviceB.privateJwk);
    await expect(unwrapVaultKey(wrapA, deviceB.privateJwk)).rejects.toThrow();

    const encrypted = await encryptVaultItem(unwrappedA, { text: "我对花生过敏" });
    const decrypted = await decryptVaultItem(unwrappedB, encrypted);
    expect(decrypted.text).toBe("我对花生过敏");
    const other = await decryptVaultItem(vault2, encrypted);
    expect(other.text).toBe("我对花生过敏");
    const rotated = await encryptVaultItem(unwrappedA, { text: "轮换后" }, 3);
    expect(rotated.key_version).toBe(3);
    expect((await decryptVaultItem(unwrappedB, rotated)).text).toBe("轮换后");
    expect(
      nextVaultKeyVersion(
        [
          {
            id: "d1",
            label: "A",
            algorithm: "ECDH-P256",
            public_key_jwk: deviceA.publicJwk,
            status: "active",
            wrapped_keys: [
              { key_version: 1, algorithm: "x", wrapped_key: "w" },
              { key_version: 2, algorithm: "x", wrapped_key: "w" },
            ],
          },
        ],
        [{ key_version: 2 }, { key_version: 4 }],
      ),
    ).toBe(5);
    await expect(
      decryptVaultItem(unwrappedB, {
        nonce: encrypted.nonce,
        ciphertext: encrypted.ciphertext.slice(0, -2) + "AA",
      }),
    ).rejects.toThrow();
    await expect(importVaultRecoveryKey("bad")).rejects.toThrow();
  });

  it("persists device identity locally and clears it", async () => {
    clearDeviceIdentity();
    const identity = await createDeviceIdentity("Laptop");
    saveDeviceIdentity({ ...identity, deviceId: "dev-1" });
    const loaded = loadDeviceIdentity();
    expect(loaded?.deviceId).toBe("dev-1");
    expect(loaded?.label).toBe("Laptop");
    clearDeviceIdentity();
    expect(loadDeviceIdentity()).toBeNull();
  });

  it("decrypts vault sync into ephemeral chat context with auth fetch", async () => {
    const vault = await generateVaultKey();
    const identity = await createDeviceIdentity("Laptop");
    saveDeviceIdentity({ ...identity, deviceId: "dev-1" });
    const wrapped = await wrapVaultKeyForDevice(vault, identity.publicJwk);
    const encrypted = await encryptVaultItem(vault, { text: "我喜欢乌龙茶" });
    const calls: Array<{ url: string; auth?: string }> = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const headers = (init?.headers ?? {}) as Record<string, string>;
        calls.push({ url, auth: headers.Authorization });
        const data = url.includes("/personal/e2ee/devices")
          ? {
              items: [
                {
                  id: "dev-1",
                  label: "Laptop",
                  algorithm: "ECDH-P256",
                  public_key_jwk: identity.publicJwk,
                  status: "active",
                  wrapped_keys: [
                    {
                      key_version: 1,
                      algorithm: "ECDH-P256+HKDF-SHA256+A256GCM",
                      wrapped_key: wrapped,
                    },
                  ],
                },
              ],
              total: 1,
            }
          : {
              cursor: "v1:2",
              full: true,
              has_more: false,
              head_seq: 2,
              items: [
                {
                  item_id: "mem-1",
                  seq: 1,
                  key_version: 1,
                  alg: "AES-256-GCM",
                  nonce: encrypted.nonce,
                  ciphertext: encrypted.ciphertext,
                  deleted: false,
                },
                {
                  item_id: "mem-2",
                  seq: 2,
                  key_version: 1,
                  alg: "AES-256-GCM",
                  nonce: "",
                  ciphertext: "",
                  deleted: true,
                },
              ],
            };
        return {
          ok: true,
          status: 200,
          json: async () => ({ code: 0, message: "ok", data }),
        } as Response;
      }),
    );
    const result = await loadEphemeralE2eeMemory("tok-1");
    expect(result).toEqual([{ id: "mem-1", text: "我喜欢乌龙茶" }]);
    expect(calls.every((c) => c.auth === "Bearer tok-1")).toBe(true);
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        throw new Error("offline");
      }),
    );
    expect(await loadEphemeralE2eeMemory("tok-1")).toEqual([]);
    expect(await loadEphemeralE2eeMemory(null)).toEqual([]);
  });

  it("paginates memory sync until has_more is false", async () => {
    const vault = await generateVaultKey();
    const identity = await createDeviceIdentity("Laptop");
    saveDeviceIdentity({ ...identity, deviceId: "dev-page" });
    const wrapped = await wrapVaultKeyForDevice(vault, identity.publicJwk);
    const itemA = await encryptVaultItem(vault, { text: "第一页记忆" });
    const itemB = await encryptVaultItem(vault, { text: "第二页记忆" });
    const syncUrls: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.includes("/personal/e2ee/devices")) {
          return {
            ok: true,
            status: 200,
            json: async () => ({
              code: 0,
              message: "ok",
              data: {
                items: [
                  {
                    id: "dev-page",
                    label: "Laptop",
                    algorithm: "ECDH-P256",
                    public_key_jwk: identity.publicJwk,
                    status: "active",
                    wrapped_keys: [
                      { key_version: 1, algorithm: "x", wrapped_key: wrapped },
                    ],
                  },
                ],
                total: 1,
              },
            }),
          } as Response;
        }
        syncUrls.push(url);
        const second = url.includes("cursor=v1%3A1");
        const data = {
          cursor: second ? "v1:2" : "v1:1",
          full: !second,
          has_more: !second,
          head_seq: 2,
          items: second
            ? [
                {
                  item_id: "mem-b",
                  seq: 2,
                  key_version: 1,
                  alg: "AES-256-GCM",
                  nonce: itemB.nonce,
                  ciphertext: itemB.ciphertext,
                  deleted: false,
                },
              ]
            : [
                {
                  item_id: "mem-a",
                  seq: 1,
                  key_version: 1,
                  alg: "AES-256-GCM",
                  nonce: itemA.nonce,
                  ciphertext: itemA.ciphertext,
                  deleted: false,
                },
              ],
        };
        return {
          ok: true,
          status: 200,
          json: async () => ({ code: 0, message: "ok", data }),
        } as Response;
      }),
    );
    const result = await loadEphemeralE2eeMemory("tok-p");
    expect(result.map((item) => item.text)).toEqual(["第一页记忆", "第二页记忆"]);
    expect(syncUrls.length).toBe(2);
    expect(syncUrls[1]).toContain("cursor=v1%3A1");
  });
});
