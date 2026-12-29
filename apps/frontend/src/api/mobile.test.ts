import { afterEach, describe, expect, it, vi } from "vitest";

const backing = new Map<string, string>();
vi.stubGlobal("localStorage", {
  getItem: (k: string) => backing.get(k) ?? null,
  setItem: (k: string, v: string) => void backing.set(k, String(v)),
  removeItem: (k: string) => void backing.delete(k),
  clear: () => backing.clear(),
  key: () => null,
  length: 0,
});

const { mobileAPI, mobileAdminAPI, MobileUnauthorizedError } = await import(
  "./mobile"
);
const useAuthStore = (await import("../stores/useAuthStore")).default;

const originalFetch = globalThis.fetch;

afterEach(() => {
  vi.stubGlobal("fetch", originalFetch);
  useAuthStore.getState().logout();
});

interface FetchCall {
  url: string;
  init?: RequestInit;
}

function mockFetch(data: unknown, status = 200): FetchCall[] {
  const calls: FetchCall[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    calls.push({ url: String(input), init });
    if (status >= 400) {
      return {
        ok: false,
        status,
        text: async () =>
          JSON.stringify({ code: status, message: "设备未授权或已撤销", data: null }),
      };
    }
    return {
      ok: true,
      status,
      json: async () => ({ code: 0, message: "ok", data }),
    };
  });
  vi.stubGlobal("fetch", fetchMock);
  return calls;
}

describe("mobileAPI", () => {
  it("pairs with code/device_name and sends no Authorization header", async () => {
    const calls = mockFetch({ token: "amtm_t", device: { id: "d1", name: "Phone" } });
    const result = await mobileAPI.pair("ABCDE-FGHJK", "Phone");
    expect(result.token).toBe("amtm_t");
    expect(calls[0]?.url).toBe("/api/mobile/pair");
    expect(calls[0]?.init?.method).toBe("POST");
    expect(calls[0]?.init?.body).toBe(
      JSON.stringify({ code: "ABCDE-FGHJK", device_name: "Phone" }),
    );
    const headers = calls[0]?.init?.headers as Record<string, string>;
    expect(headers.Authorization).toBeUndefined();
    expect(headers["Content-Type"]).toBe("application/json");
  });

  it("uses the device token and sends scoped mobile endpoints", async () => {
    const calls = mockFetch({ items: [] });
    await mobileAPI.me("amtm_token");
    await mobileAPI.config("amtm_token");
    await mobileAPI.inbox("amtm_token");
    await mobileAPI.tasks("amtm_token", { limit: 20, offset: 40 });
    await mobileAPI.task("amtm_token", "task/1");
    await mobileAPI.controlTask("amtm_token", "t1", {
      action: "steer",
      text: "go",
    });
    await mobileAPI.respondAttention("amtm_token", "a1", { answer: "yes" });
    await mobileAPI.subscribePush("amtm_token", {
      endpoint: "https://push.example/x",
      p256dh: "p",
      auth: "a",
      locale: "zh-CN",
    });
    await mobileAPI.unsubscribePush("amtm_token", "https://push.example/x");
    await mobileAPI.logout("amtm_token");

    const urls = calls.map((c) => c.url);
    expect(urls).toEqual([
      "/api/mobile/me",
      "/api/mobile/config",
      "/api/mobile/inbox",
      "/api/mobile/tasks?limit=20&offset=40",
      "/api/mobile/tasks/task%2F1",
      "/api/mobile/tasks/t1/control",
      "/api/mobile/attention/a1/respond",
      "/api/mobile/push/subscriptions",
      "/api/mobile/push/subscriptions",
      "/api/mobile/logout",
    ]);
    for (const call of calls) {
      const headers = call.init?.headers as Record<string, string>;
      expect(headers.Authorization).toBe("Bearer amtm_token");
    }
    expect(calls[5]?.init?.method).toBe("POST");
    expect(calls[5]?.init?.body).toBe(
      JSON.stringify({ action: "steer", text: "go" }),
    );
    expect(calls[6]?.init?.body).toBe(JSON.stringify({ answer: "yes" }));
    expect(calls[8]?.init?.method).toBe("DELETE");
    expect(calls[8]?.init?.body).toBe(
      JSON.stringify({ endpoint: "https://push.example/x" }),
    );
    expect(calls[9]?.init?.method).toBe("POST");
  });

  it("turns 401 into MobileUnauthorizedError", async () => {
    mockFetch(null, 401);
    await expect(mobileAPI.me("amtm_revoked")).rejects.toBeInstanceOf(
      MobileUnauthorizedError,
    );
  });

  it("admin management uses desktop JWT through apiClient", async () => {
    useAuthStore.setState({ token: "desktop-jwt" });
    const calls = mockFetch({ code: "ABCDE-FGHJK", expires_in: 600, qr_svg: "<svg/>" });
    await mobileAdminAPI.pairingCode("http://localhost:3000");
    const headers = calls[0]?.init?.headers as Record<string, string>;
    expect(calls[0]?.url).toBe("/api/mobile/pairing-codes");
    expect(calls[0]?.init?.method).toBe("POST");
    expect(calls[0]?.init?.body).toBe(
      JSON.stringify({ base_url: "http://localhost:3000" }),
    );
    expect(headers.Authorization).toBe("Bearer desktop-jwt");

    const calls2 = mockFetch({ devices: [], push: {}, pair_url_configured: false });
    await mobileAdminAPI.devices();
    expect(calls2[0]?.url).toBe("/api/mobile/devices");

    const calls3 = mockFetch({ ok: true, id: "d/1" });
    await mobileAdminAPI.revokeDevice("d/1");
    expect(calls3[0]?.url).toBe("/api/mobile/devices/d%2F1");
    expect(calls3[0]?.init?.method).toBe("DELETE");
    expect((calls3[0]?.init?.headers as Record<string, string>).Authorization).toBe(
      "Bearer desktop-jwt",
    );
    // 非管理员/设备不存在时错误要传给调用方，不能把撤销当成功
    mockFetch({ code: 404, message: "设备不存在", data: null }, 404);
    await expect(mobileAdminAPI.revokeDevice("missing")).rejects.toThrow();
  });
});
