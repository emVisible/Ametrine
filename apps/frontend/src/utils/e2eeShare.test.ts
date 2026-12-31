import { describe, expect, it } from "vitest";
import {
  decryptSharePayload,
  encryptSharePayload,
  rewrapShareKey,
} from "./e2eeShare";

describe("e2ee_space client share crypto", () => {
  it("round-trips plaintext with passphrase-wrapped share key", async () => {
    const plaintext = "共享的 e2ee 内容：季度计划与边界。";
    const first = await encryptSharePayload(plaintext, "correct horse battery");
    expect(first.wrappedKey.length).toBeGreaterThan(80);
    expect(first.ciphertext.length).toBeGreaterThan(40);
    expect(first.wrappedKey.length).toBeLessThan(16384);
    expect(await decryptSharePayload(first.ciphertext, first.wrappedKey, "correct horse battery")).toBe(plaintext);
    const second = await encryptSharePayload(plaintext, "correct horse battery");
    expect(second.wrappedKey).not.toBe(first.wrappedKey);
    expect(second.ciphertext).not.toBe(first.ciphertext);
  });

  it("rejects wrong passphrase, tampered ciphertext and empty inputs", async () => {
    const enc = await encryptSharePayload("secret payload", "pass-1");
    await expect(decryptSharePayload(enc.ciphertext, enc.wrappedKey, "pass-2")).rejects.toThrow(
      "口令",
    );
    await expect(
      decryptSharePayload(enc.ciphertext.slice(0, -2) + "AA", enc.wrappedKey, "pass-1"),
    ).rejects.toThrow();
    await expect(decryptSharePayload("not-envelope", enc.wrappedKey, "pass-1")).rejects.toThrow();
    await expect(encryptSharePayload("  ", "pass-1")).rejects.toThrow();
    await expect(encryptSharePayload("text", "")).rejects.toThrow();
    await expect(decryptSharePayload(enc.ciphertext, enc.wrappedKey, "")).rejects.toThrow();
  });

  it("rewraps the same share key for a new passphrase without re-encrypting payload", async () => {
    const enc = await encryptSharePayload("rotate me", "old-pass");
    const rewrapped = await rewrapShareKey(enc.wrappedKey, "old-pass", "new-pass");
    expect(rewrapped).not.toBe(enc.wrappedKey);
    expect(await decryptSharePayload(enc.ciphertext, rewrapped, "new-pass")).toBe("rotate me");
    await expect(decryptSharePayload(enc.ciphertext, rewrapped, "old-pass")).rejects.toThrow();
    await expect(rewrapShareKey(enc.wrappedKey, "wrong", "x")).rejects.toThrow();
  });
});
