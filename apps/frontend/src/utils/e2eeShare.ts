// ShareContract e2ee_space 客户端加密：口令派生 KEK 包裹共享密钥 + AES-256-GCM 载荷。
// 服务端只保存不透明 wrapped_key 与 ciphertext；口令与明文不离开浏览器。

const SHARE_E2EE_VERSION = 1;
const PBKDF2_ITERATIONS = 210_000;
const KEY_AAD = "ametrine.share.e2ee.v1:key";
const PAYLOAD_AAD = "ametrine.share.e2ee.v1:payload";

export interface WrappedShareKeyEnvelope {
  v: number;
  alg: "AES-256-GCM";
  kdf: "PBKDF2-SHA256";
  iterations: number;
  salt: string;
  iv: string;
  ct: string;
}

export interface ShareCiphertextEnvelope {
  v: number;
  alg: "AES-256-GCM";
  iv: string;
  ct: string;
}

function subtle(): SubtleCrypto {
  const value = globalThis.crypto?.subtle;
  if (!value) throw new Error("当前环境不支持 Web Crypto");
  return value;
}

function randomBytes(length: number): Uint8Array<ArrayBuffer> {
  const out = new Uint8Array(new ArrayBuffer(length));
  globalThis.crypto.getRandomValues(out);
  return out;
}

function utf8Encode(text: string): Uint8Array<ArrayBuffer> {
  const encoded = new TextEncoder().encode(text);
  const out = new Uint8Array(new ArrayBuffer(encoded.length));
  out.set(encoded);
  return out;
}

function utf8Decode(bytes: ArrayBuffer): string {
  return new TextDecoder().decode(bytes);
}

function b64urlEncode(bytes: Uint8Array): string {
  let binary = "";
  for (let i = 0; i < bytes.length; i += 1) {
    binary += String.fromCharCode(bytes[i] ?? 0);
  }
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/g, "");
}

function b64urlDecode(text: string): Uint8Array<ArrayBuffer> {
  const normalized = String(text || "").replace(/-/g, "+").replace(/_/g, "/");
  if (!/^[A-Za-z0-9+/]+={0,2}$/.test(normalized)) {
    throw new Error("无效的 base64url 数据");
  }
  const binary = atob(normalized + "=".repeat((4 - (normalized.length % 4)) % 4));
  const out = new Uint8Array(new ArrayBuffer(binary.length));
  for (let i = 0; i < binary.length; i += 1) out[i] = binary.charCodeAt(i);
  return out;
}

function encodeEnvelope(value: unknown): string {
  return b64urlEncode(utf8Encode(JSON.stringify(value)));
}

function decodeEnvelope<T>(text: string): T {
  try {
    const parsed = JSON.parse(utf8Decode(b64urlDecode(text).buffer)) as T;
    if (!parsed || typeof parsed !== "object") throw new Error("信封不是对象");
    return parsed;
  } catch (err) {
    throw new Error(
      `不支持的共享密文信封：${err instanceof Error ? err.message : "解析失败"}`,
      { cause: err },
    );
  }
}

async function deriveKek(
  passphrase: string,
  salt: Uint8Array<ArrayBuffer>,
  iterations: number,
): Promise<CryptoKey> {
  const base = await subtle().importKey(
    "raw",
    utf8Encode(passphrase),
    "PBKDF2",
    false,
    ["deriveKey"],
  );
  return subtle().deriveKey(
    {
      name: "PBKDF2",
      salt,
      iterations,
      hash: "SHA-256",
    },
    base,
    { name: "AES-GCM", length: 256 },
    false,
    ["encrypt", "decrypt"],
  );
}

async function wrapShareKeyRaw(
  shareRaw: Uint8Array<ArrayBuffer>,
  passphrase: string,
): Promise<string> {
  const salt = randomBytes(16);
  const kek = await deriveKek(passphrase, salt, PBKDF2_ITERATIONS);
  const iv = randomBytes(12);
  const ct = new Uint8Array(
    await subtle().encrypt(
      {
        name: "AES-GCM",
        iv,
        additionalData: utf8Encode(KEY_AAD),
      },
      kek,
      shareRaw,
    ),
  );
  const env: WrappedShareKeyEnvelope = {
    v: SHARE_E2EE_VERSION,
    alg: "AES-256-GCM",
    kdf: "PBKDF2-SHA256",
    iterations: PBKDF2_ITERATIONS,
    salt: b64urlEncode(salt),
    iv: b64urlEncode(iv),
    ct: b64urlEncode(ct),
  };
  return encodeEnvelope(env);
}

async function unwrapShareKeyRaw(
  wrappedKey: string,
  passphrase: string,
): Promise<Uint8Array<ArrayBuffer>> {
  const env = decodeEnvelope<WrappedShareKeyEnvelope>(wrappedKey);
  if (
    env.v !== SHARE_E2EE_VERSION ||
    env.alg !== "AES-256-GCM" ||
    env.kdf !== "PBKDF2-SHA256" ||
    !Number.isInteger(env.iterations) ||
    env.iterations < 1000 ||
    env.iterations > 1_000_000
  ) {
    throw new Error("不支持的包裹密钥格式");
  }
  const salt = b64urlDecode(env.salt);
  if (salt.length < 16) throw new Error("包裹密钥盐值过短");
  const iv = b64urlDecode(env.iv);
  if (iv.length !== 12) throw new Error("包裹密钥 IV 非法");
  const kek = await deriveKek(passphrase, salt, env.iterations);
  try {
    const raw = await subtle().decrypt(
      {
        name: "AES-GCM",
        iv,
        additionalData: utf8Encode(KEY_AAD),
      },
      kek,
      b64urlDecode(env.ct),
    );
    if (raw.byteLength !== 32) throw new Error("共享密钥长度非法");
    return new Uint8Array(raw);
  } catch {
    throw new Error("共享口令错误或包裹密钥已损坏");
  }
}

export async function encryptSharePayload(
  plaintext: string,
  passphrase: string,
): Promise<{ wrappedKey: string; ciphertext: string }> {
  const text = String(plaintext ?? "");
  const secret = String(passphrase ?? "");
  if (!text.trim()) throw new Error("明文内容不能为空");
  if (!secret.trim()) throw new Error("共享口令不能为空");
  const shareRaw = randomBytes(32);
  const wrappedKey = await wrapShareKeyRaw(shareRaw, secret);
  const shareKey = await subtle().importKey(
    "raw",
    shareRaw,
    { name: "AES-GCM", length: 256 },
    false,
    ["encrypt"],
  );
  const iv = randomBytes(12);
  const ct = new Uint8Array(
    await subtle().encrypt(
      { name: "AES-GCM", iv, additionalData: utf8Encode(PAYLOAD_AAD) },
      shareKey,
      utf8Encode(text),
    ),
  );
  const envelope: ShareCiphertextEnvelope = {
    v: SHARE_E2EE_VERSION,
    alg: "AES-256-GCM",
    iv: b64urlEncode(iv),
    ct: b64urlEncode(ct),
  };
  return { wrappedKey, ciphertext: encodeEnvelope(envelope) };
}

export async function decryptSharePayload(
  ciphertext: string,
  wrappedKey: string,
  passphrase: string,
): Promise<string> {
  const secret = String(passphrase ?? "");
  if (!secret.trim()) throw new Error("共享口令不能为空");
  const shareRaw = await unwrapShareKeyRaw(wrappedKey, secret);
  const env = decodeEnvelope<ShareCiphertextEnvelope>(ciphertext);
  if (env.v !== SHARE_E2EE_VERSION || env.alg !== "AES-256-GCM") {
    throw new Error("不支持的共享密文格式");
  }
  const iv = b64urlDecode(env.iv);
  if (iv.length !== 12) throw new Error("密文 IV 非法");
  const shareKey = await subtle().importKey(
    "raw",
    shareRaw,
    { name: "AES-GCM", length: 256 },
    false,
    ["decrypt"],
  );
  try {
    const plain = await subtle().decrypt(
      { name: "AES-GCM", iv, additionalData: utf8Encode(PAYLOAD_AAD) },
      shareKey,
      b64urlDecode(env.ct),
    );
    return utf8Decode(plain);
  } catch {
    throw new Error("密文校验失败或已被篡改");
  }
}

/** 轮换口令但不重新加密载荷：解开旧包裹并用新口令重新包裹同一共享密钥。 */
export async function rewrapShareKey(
  wrappedKey: string,
  oldPassphrase: string,
  newPassphrase: string,
): Promise<string> {
  if (!String(newPassphrase ?? "").trim()) throw new Error("新共享口令不能为空");
  const shareRaw = await unwrapShareKeyRaw(wrappedKey, oldPassphrase);
  return wrapShareKeyRaw(shareRaw, newPassphrase);
}
