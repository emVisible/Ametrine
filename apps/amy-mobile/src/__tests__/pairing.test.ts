import {
  attentionKindKey,
  attentionOptions,
  isValidPairingCode,
  normalizeBaseUrl,
  parsePairingQr,
  reportStateKey,
  resolveNotificationRoute,
  stageKey,
} from "../helpers/pairing";

describe("pairing helpers", () => {
  it("normalizes HTTPS URLs and dev HTTP hosts only", () => {
    expect(normalizeBaseUrl("https://ametrine.example.com/")).toEqual({
      ok: true,
      value: "https://ametrine.example.com",
    });
    expect(normalizeBaseUrl("https://example.com/ametrine/")).toEqual({
      ok: true,
      value: "https://example.com/ametrine",
    });
    expect(normalizeBaseUrl("http://localhost:3000") ).toEqual({
      ok: true,
      value: "http://localhost:3000",
    });
    expect(normalizeBaseUrl("http://192.168.1.20:3000")).toEqual({
      ok: true,
      value: "http://192.168.1.20:3000",
    });
    expect(normalizeBaseUrl("http://172.16.5.4:3000").ok).toBe(true);
    expect(normalizeBaseUrl("http://example.com")).toEqual({
      ok: false,
      reason: "insecure",
    });
    expect(normalizeBaseUrl("http://172.32.0.1")).toEqual({
      ok: false,
      reason: "insecure",
    });
    expect(normalizeBaseUrl("ftp://example.com")).toEqual({
      ok: false,
      reason: "insecure",
    });
    expect(normalizeBaseUrl("") ).toEqual({ ok: false, reason: "empty" });
    expect(normalizeBaseUrl("not a url")).toEqual({
      ok: false,
      reason: "invalid",
    });
    expect(normalizeBaseUrl("https://user:pw@example.com")).toEqual({
      ok: false,
      reason: "invalid",
    });
    expect(normalizeBaseUrl("https://example.com/?x=1")).toEqual({
      ok: false,
      reason: "invalid",
    });
  });

  it("parses desktop pairing QR URLs and rejects anything else", () => {
    expect(
      parsePairingQr(
        "https://ametrine.example.com/m/pair?code=27HJU-QUQHE",
      ),
    ).toEqual({
      baseUrl: "https://ametrine.example.com",
      code: "27HJU-QUQHE",
    });
    expect(
      parsePairingQr(
        "https://example.com/ametrine/m/pair?code=27HJU-QUQHE",
      ),
    ).toEqual({
      baseUrl: "https://example.com/ametrine",
      code: "27HJU-QUQHE",
    });
    expect(
      parsePairingQr("http://192.168.1.8:3000/m/pair?code=27HJU-QUQHE"),
    ).toEqual({
      baseUrl: "http://192.168.1.8:3000",
      code: "27HJU-QUQHE",
    });
    expect(parsePairingQr("https://ametrine.example.com/other?code=27HJU-QUQHE")).toBeNull();
    expect(parsePairingQr("https://ametrine.example.com/m/pair?code=SHORT")).toBeNull();
    expect(parsePairingQr("https://ametrine.example.com/m/pair")).toBeNull();
    expect(parsePairingQr("not-a-url")).toBeNull();
    expect(parsePairingQr("")).toBeNull();
    expect(parsePairingQr("http://example.com/m/pair?code=27HJU-QUQHE")).toBeNull();
  });

  it("validates pairing code format", () => {
    expect(isValidPairingCode("27HJU-QUQHE")).toBe(true);
    expect(isValidPairingCode(" 27hju quqhe ")).toBe(true);
    expect(isValidPairingCode("27HJU-QUQH0")).toBe(false);
    expect(isValidPairingCode("ABC")).toBe(false);
  });

  it("normalizes attention options and maps kinds/stages", () => {
    expect(
      attentionOptions([
        "允许",
        { value: "a", label: "方案 A" },
        { id: "b", label: "方案 B" },
        { value: null },
        null,
      ]),
    ).toEqual([
      { value: "允许", label: "允许" },
      { value: "a", label: "方案 A" },
      { value: "b", label: "方案 B" },
    ]);
    expect(attentionKindKey("approval")).toBe("attention.kindApproval");
    expect(attentionKindKey("weird")).toBe("attention.kindGeneric");
    expect(stageKey("review_ready")).toBe("stage.reviewReady");
    expect(stageKey("needs_you")).toBe("stage.needsYou");
    expect(stageKey("weird")).toBe("stage.working");
    expect(reportStateKey("ready")).toBe("report.ready");
    expect(reportStateKey("weird")).toBeNull();
  });

  it("maps notification payloads to app routes", () => {
    expect(resolveNotificationRoute({ attention_id: "a1", task_id: "t1" })).toBe(
      "/(tabs)?attention=a1",
    );
    expect(resolveNotificationRoute({ attention_id: null, task_id: "t/1" })).toBe(
      "/task/t%2F1",
    );
    expect(resolveNotificationRoute({})).toBe("/(tabs)");
    expect(resolveNotificationRoute(null)).toBe("/(tabs)");
  });
});
