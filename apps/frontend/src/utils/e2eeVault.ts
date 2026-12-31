// E2EE 记忆保险库客户端加密：Web Crypto ECDH-P256 + HKDF-SHA256 + AES-256-GCM。
// 服务端只存设备公钥、密钥包裹密文与条目密文；私钥只保存在本设备 localStorage。
// 注意：本地存储私钥可被同源脚本读取，XSS 防护仍是前提；恢复密钥可把保险库绑到新设备。

import { API_BASE } from "../api/base";

export interface StoredDeviceIdentity {
  deviceId?: string;
  label: string;
  publicJwk: Record<string, unknown>;
  privateJwk: Record<string, unknown>;
}

export interface E2eeDevice {
  id: string;
  label: string;
  algorithm: string;
  public_key_jwk: Record<string, unknown>;
  status: "active" | "revoked";
  wrapped_keys: {
    key_version: number;
    algorithm: string;
    wrapped_key: string;
    created_at?: string | null;
  }[];
  created_at?: string | null;
  revoked_at?: string | null;
}

export interface E2eeSyncItem {
  item_id: string;
  seq: number;
  key_version: number;
  alg: string;
  nonce: string;
  ciphertext: string;
  deleted: boolean;
  updated_at?: string | null;
}

export interface E2eeSyncResult {
  cursor: string;
  full: boolean;
  has_more: boolean;
  head_seq: number;
  items: E2eeSyncItem[];
  server_time?: string | null;
}

export interface EncryptedVaultItem {
  nonce: string;
  ciphertext: string;
  alg: string;
  key_version: number;
}

const DEVICE_KEY = "ametrine.e2ee.device.v1";
const CURSOR_KEY = "ametrine.e2ee.sync.cursor.v1";

export function b64urlEncode(bytes: Uint8Array): string {
  let binary = "";
  for (let i = 0; i < bytes.length; i += 1) {
    binary += String.fromCharCode(bytes[i] ?? 0);
  }
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/g, "");
}

export function b64urlDecode(text: string): Uint8Array {
  const normalized = text.replace(/-/g, "+").replace(/_/g, "/");
  const padded = normalized + "=".repeat((4 - (normalized.length % 4)) % 4);
  const binary = atob(padded);
  const out = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i += 1) out[i] = binary.charCodeAt(i);
  return out;
}

function utf8Encode(text: string): Uint8Array {
  return new TextEncoder().encode(text);
}

function utf8Decode(bytes: Uint8Array): string {
  return new TextDecoder().decode(bytes);
}

function asBufferSource(bytes: Uint8Array): ArrayBuffer {
  const copy = new Uint8Array(new ArrayBuffer(bytes.byteLength));
  copy.set(bytes);
  return copy.buffer;
}

function subtle(): SubtleCrypto {
  const value = globalThis.crypto?.subtle;
  if (!value) throw new Error("当前环境不支持 Web Crypto");
  return value;
}

function randomBytes(length: number): Uint8Array {
  const out = new Uint8Array(length);
  globalThis.crypto.getRandomValues(out);
  return out;
}

export async function generateVaultKey(): Promise<CryptoKey> {
  return (await subtle().generateKey(
    { name: "AES-GCM", length: 256 },
    true,
    ["encrypt", "decrypt"],
  )) as CryptoKey;
}

export async function exportVaultRecoveryKey(vaultKey: CryptoKey): Promise<string> {
  const raw = await subtle().exportKey("raw", vaultKey);
  return b64urlEncode(new Uint8Array(raw));
}

export async function importVaultRecoveryKey(code: string): Promise<CryptoKey> {
  const clean = code.trim();
  let raw: Uint8Array;
  try {
    raw = b64urlDecode(clean);
  } catch {
    throw new Error("恢复密钥格式不合法");
  }
  if (raw.length !== 32) throw new Error("恢复密钥长度不合法");
  return (await subtle().importKey(
    "raw",
    asBufferSource(raw),
    { name: "AES-GCM", length: 256 },
    true,
    ["encrypt", "decrypt"],
  )) as CryptoKey;
}

export async function createDeviceIdentity(
  label: string,
): Promise<StoredDeviceIdentity> {
  const pair = (await subtle().generateKey(
    { name: "ECDH", namedCurve: "P-256" },
    true,
    ["deriveBits"],
  )) as CryptoKeyPair;
  const pub = (await subtle().exportKey("jwk", pair.publicKey)) as Record<string, unknown>;
  const priv = (await subtle().exportKey("jwk", pair.privateKey)) as Record<string, unknown>;
  const publicJwk: Record<string, unknown> = {
    kty: "EC",
    crv: "P-256",
    x: pub.x,
    y: pub.y,
    ext: true,
    key_ops: ["deriveKey", "deriveBits"],
  };
  return { label: label.trim() || "This device", publicJwk, privateJwk: priv };
}

export function loadDeviceIdentity(): StoredDeviceIdentity | null {
  try {
    const raw = localStorage.getItem(DEVICE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as StoredDeviceIdentity;
    if (!parsed?.privateJwk || !parsed?.publicJwk) return null;
    return parsed;
  } catch {
    return null;
  }
}

export function saveDeviceIdentity(identity: StoredDeviceIdentity): void {
  try {
    localStorage.setItem(DEVICE_KEY, JSON.stringify(identity));
  } catch {
    // 本地存储不可用时仍可在内存态使用本轮保险库，刷新后需重新绑定
  }
}

export function clearDeviceIdentity(): void {
  try {
    localStorage.removeItem(DEVICE_KEY);
  } catch {
    // ignore
  }
}

export function loadSyncCursor(): string | null {
  try {
    return localStorage.getItem(CURSOR_KEY);
  } catch {
    return null;
  }
}

export function saveSyncCursor(cursor: string): void {
  try {
    localStorage.setItem(CURSOR_KEY, cursor);
  } catch {
    // ignore
  }
}

function deriveWrapKey(
  sharedBits: ArrayBuffer,
  salt: Uint8Array,
): Promise<CryptoKey> {
  return (async () => {
    const base = await subtle().importKey("raw", sharedBits, "HKDF", false, [
      "deriveKey",
    ]);
    return subtle().deriveKey(
      {
        name: "HKDF",
        hash: "SHA-256",
        salt: salt as BufferSource,
        info: utf8Encode("ametrine-e2ee-v1") as BufferSource,
      },
      base,
      { name: "AES-GCM", length: 256 },
      false,
      ["encrypt", "decrypt"],
    );
  })();
}

export async function wrapVaultKeyForDevice(
  vaultKey: CryptoKey,
  recipientPublicJwk: Record<string, unknown>,
): Promise<string> {
  const rawVault = new Uint8Array(await subtle().exportKey("raw", vaultKey));
  const recipient = await subtle().importKey(
    "jwk",
    recipientPublicJwk as JsonWebKey,
    { name: "ECDH", namedCurve: "P-256" },
    false,
    [],
  );
  const ephemeral = (await subtle().generateKey(
    { name: "ECDH", namedCurve: "P-256" },
    true,
    ["deriveBits"],
  )) as CryptoKeyPair;
  const sharedBits = await subtle().deriveBits(
    { name: "ECDH", public: recipient },
    ephemeral.privateKey,
    256,
  );
  const salt = randomBytes(16);
  const wrapKey = await deriveWrapKey(sharedBits, salt);
  const iv = randomBytes(12);
  const ciphertext = new Uint8Array(
    await subtle().encrypt(
      { name: "AES-GCM", iv: iv as BufferSource },
      wrapKey,
      rawVault as BufferSource,
    ),
  );
  const epk = (await subtle().exportKey("jwk", ephemeral.publicKey)) as Record<
    string,
    unknown
  >;
  const envelope = {
    v: 1,
    alg: "ECDH-P256+HKDF-SHA256+A256GCM",
    epk: { kty: "EC", crv: "P-256", x: epk.x, y: epk.y },
    salt: b64urlEncode(salt),
    iv: b64urlEncode(iv),
    ct: b64urlEncode(ciphertext),
  };
  return b64urlEncode(utf8Encode(JSON.stringify(envelope)));
}

export async function unwrapVaultKey(
  wrappedKey: string,
  privateJwk: Record<string, unknown>,
): Promise<CryptoKey> {
  let envelope: {
    v?: number;
    alg?: string;
    epk?: Record<string, unknown>;
    salt?: string;
    iv?: string;
    ct?: string;
  };
  try {
    envelope = JSON.parse(utf8Decode(b64urlDecode(wrappedKey.trim())));
  } catch {
    throw new Error("密钥包裹格式不合法");
  }
  if (
    envelope.v !== 1 ||
    envelope.alg !== "ECDH-P256+HKDF-SHA256+A256GCM" ||
    !envelope.epk ||
    !envelope.salt ||
    !envelope.iv ||
    !envelope.ct
  ) {
    throw new Error("不支持的密钥包裹版本");
  }
  const privateKey = await subtle().importKey(
    "jwk",
    privateJwk as JsonWebKey,
    { name: "ECDH", namedCurve: "P-256" },
    false,
    ["deriveBits"],
  );
  const epk = await subtle().importKey(
    "jwk",
    envelope.epk as JsonWebKey,
    { name: "ECDH", namedCurve: "P-256" },
    false,
    [],
  );
  const sharedBits = await subtle().deriveBits(
    { name: "ECDH", public: epk },
    privateKey,
    256,
  );
  const wrapKey = await deriveWrapKey(sharedBits, b64urlDecode(envelope.salt));
  const rawVault = await subtle().decrypt(
    {
      name: "AES-GCM",
      iv: b64urlDecode(envelope.iv) as BufferSource,
    },
    wrapKey,
    b64urlDecode(envelope.ct) as BufferSource,
  );
  return (await subtle().importKey(
    "raw",
    rawVault,
    { name: "AES-GCM", length: 256 },
    true,
    ["encrypt", "decrypt"],
  )) as CryptoKey;
}

export async function encryptVaultItem(
  vaultKey: CryptoKey,
  payload: Record<string, unknown>,
  keyVersion = 1,
): Promise<EncryptedVaultItem> {
  const iv = randomBytes(12);
  const plaintext = utf8Encode(JSON.stringify({ v: 1, ...payload }));
  const ciphertext = new Uint8Array(
    await subtle().encrypt(
      { name: "AES-GCM", iv: iv as BufferSource },
      vaultKey,
      plaintext as BufferSource,
    ),
  );
  return {
    nonce: b64urlEncode(iv),
    ciphertext: b64urlEncode(ciphertext),
    alg: "AES-256-GCM",
    key_version: keyVersion,
  };
}

export async function decryptVaultItem(
  vaultKey: CryptoKey,
  item: { nonce: string; ciphertext: string },
): Promise<Record<string, unknown>> {
  const plaintext = await subtle().decrypt(
    {
      name: "AES-GCM",
      iv: b64urlDecode(item.nonce) as BufferSource,
    },
    vaultKey,
    b64urlDecode(item.ciphertext) as BufferSource,
  );
  const parsed = JSON.parse(utf8Decode(new Uint8Array(plaintext)));
  if (!parsed || typeof parsed !== "object") throw new Error("密文内容不合法");
  return parsed as Record<string, unknown>;
}

async function fetchE2eeJson<T>(
  path: string,
  token: string,
  method = "GET",
): Promise<T> {
  const response = await fetch(`${API_BASE}${path}`, {
    method,
    headers: { Authorization: `Bearer ${token}` },
  });
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  const payload = (await response.json()) as { data?: T };
  if (payload.data === undefined) throw new Error("响应缺少 data");
  return payload.data;
}

export function nextVaultKeyVersion(
  devices: E2eeDevice[],
  items: { key_version: number }[],
): number {
  let max = 0;
  for (const item of items) {
    if (Number.isFinite(item.key_version) && item.key_version > max) {
      max = item.key_version;
    }
  }
  for (const device of devices) {
    for (const wrap of device.wrapped_keys) {
      if (Number.isFinite(wrap.key_version) && wrap.key_version > max) {
        max = wrap.key_version;
      }
    }
  }
  return max + 1;
}

/**
 * 为 Amy 对话临时解密 E2EE 保险库条目：只在本轮请求体里发送明文，不落服务端。
 * 未初始化保险库/解锁失败/网络异常时安静返回空数组，不阻塞普通对话。
 */
export async function loadEphemeralE2eeMemory(
  token: string | null,
  limit = 12,
): Promise<{ id: string; text: string }[]> {
  if (!token) return [];
  const identity = loadDeviceIdentity();
  if (!identity?.deviceId) return [];
  try {
    const { items: devices } = await fetchE2eeJson<{ items: E2eeDevice[] }>(
      "/personal/e2ee/devices",
      token,
    );
    const me = devices.find((d) => d.id === identity.deviceId);
    if (!me || me.status !== "active" || !me.wrapped_keys.length) return [];
    const wrap = [...me.wrapped_keys].sort(
      (a, b) => b.key_version - a.key_version,
    )[0];
    if (!wrap) return [];
    const vaultKey = await unwrapVaultKey(wrap.wrapped_key, identity.privateJwk);
    const syncItems: E2eeSyncItem[] = [];
    let cursor: string | null = null;
    for (let page = 0; page < 20; page += 1) {
      const query = new URLSearchParams({ limit: "500" });
      if (cursor) query.set("cursor", cursor);
      const sync = await fetchE2eeJson<E2eeSyncResult>(
        `/personal/e2ee/memory/sync?${query.toString()}`,
        token,
      );
      syncItems.push(...sync.items);
      if (!sync.has_more || !sync.cursor || sync.cursor === cursor) break;
      cursor = sync.cursor;
    }
    const out: { id: string; text: string }[] = [];
    for (const item of syncItems) {
      if (item.deleted || out.length >= limit) continue;
      try {
        const payload = await decryptVaultItem(vaultKey, item);
        const text = typeof payload.text === "string" ? payload.text.trim() : "";
        if (text) out.push({ id: item.item_id, text: text.slice(0, 2000) });
      } catch {
        // 单条解密失败（例如旧 key_version 未迁移）不影响其他条目
      }
    }
    return out;
  } catch {
    return [];
  }
}

export function newVaultItemId(): string {
  if (typeof globalThis.crypto?.randomUUID === "function") {
    return globalThis.crypto.randomUUID();
  }
  return `mem-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
}
