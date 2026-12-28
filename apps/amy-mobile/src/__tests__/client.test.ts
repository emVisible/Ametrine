import {
  AmyApiError,
  AmyUnauthorizedError,
  createAmyApi,
  friendlyPairError,
  pairDevice,
} from "../api/client";

const originalFetch = globalThis.fetch;

afterEach(() => {
  globalThis.fetch = originalFetch;
});

function mockFetch(data: unknown, status = 200) {
  const calls: { url: string; init?: RequestInit }[] = [];
  globalThis.fetch = jest.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    calls.push({ url: String(input), init });
    if (status >= 400) {
      return {
        ok: false,
        status,
        text: async () =>
          JSON.stringify({ code: status, message: "设备未授权或已撤销", data: null }),
      } as Response;
    }
    return {
      ok: true,
      status,
      json: async () => ({ code: 0, message: "ok", data }),
    } as Response;
  }) as unknown as typeof fetch;
  return calls;
}

describe("Amy API client", () => {
  it("pairs without a token and uses baseUrl", async () => {
    const calls = mockFetch({
      token: "amtm_t",
      device: { id: "d1", name: "Amy iPhone" },
    });
    const result = await pairDevice(
      "https://ametrine.example.com",
      "27HJU-QUQHE",
      "Amy iPhone",
    );
    expect(result.token).toBe("amtm_t");
    expect(calls[0]?.url).toBe("https://ametrine.example.com/api/mobile/pair");
    expect(calls[0]?.init?.method).toBe("POST");
    expect(calls[0]?.init?.body).toBe(
      JSON.stringify({ code: "27HJU-QUQHE", device_name: "Amy iPhone" }),
    );
    expect(
      (calls[0]?.init?.headers as Record<string, string>).Authorization,
    ).toBeUndefined();
  });

  it("sends device token on scoped endpoints and correct methods/bodies", async () => {
    const calls = mockFetch({ ok: true });
    const api = createAmyApi("https://ametrine.example.com", "amtm_token");
    await api.me();
    await api.inbox();
    await api.tasks();
    await api.task("t/1");
    await api.controlTask("t1", { action: "steer", text: "go" });
    await api.respondAttention("a1", { outcome: "allowed-once" });
    await api.subscribeNativePush({
      provider: "expo",
      token: "ExponentPushToken[abc]",
      platform: "ios",
      locale: "zh-CN",
    });
    await api.unsubscribeNativePush("ExponentPushToken[abc]");
    await api.logout();
    const urls = calls.map((c) => c.url.replace("https://ametrine.example.com", ""));
    expect(urls).toEqual([
      "/api/mobile/me",
      "/api/mobile/inbox",
      "/api/mobile/tasks?limit=20&offset=0",
      "/api/mobile/tasks/t%2F1",
      "/api/mobile/tasks/t1/control",
      "/api/mobile/attention/a1/respond",
      "/api/mobile/push/native-tokens",
      "/api/mobile/push/native-tokens",
      "/api/mobile/logout",
    ]);
    for (const call of calls) {
      expect((call.init?.headers as Record<string, string>).Authorization).toBe(
        "Bearer amtm_token",
      );
    }
    expect(calls[4]?.init?.body).toBe(
      JSON.stringify({ action: "steer", text: "go" }),
    );
    expect(calls[5]?.init?.body).toBe(
      JSON.stringify({ outcome: "allowed-once" }),
    );
    expect(calls[7]?.init?.method).toBe("DELETE");
    expect(calls[7]?.init?.body).toBe(
      JSON.stringify({ token: "ExponentPushToken[abc]" }),
    );
  });

  it("calls mobile project read and message endpoints with the device token", async () => {
    const calls = mockFetch({ ok: true });
    const api = createAmyApi("https://ametrine.example.com", "amtm_token");
    await api.projects();
    await api.project("p 1");
    await api.projectCheckpoints("p 1", "s/1", 20, 5);
    await api.sendProjectMessage("p 1", { text: "继续" });
    expect(
      calls.map((c) => c.url.replace("https://ametrine.example.com", "")),
    ).toEqual([
      "/api/mobile/projects",
      "/api/mobile/projects/p%201",
      "/api/mobile/projects/p%201/sessions/s%2F1/checkpoints?limit=20&offset=5",
      "/api/mobile/projects/p%201/messages",
    ]);
    expect(calls[3]?.init?.method).toBe("POST");
    expect(calls[3]?.init?.body).toBe(JSON.stringify({ text: "继续" }));
    for (const call of calls) {
      expect((call.init?.headers as Record<string, string>).Authorization).toBe(
        "Bearer amtm_token",
      );
    }
  });

  it("calls dispatch options and task create with the device token", async () => {
    const calls = mockFetch({ id: "t1" });
    const api = createAmyApi("https://ametrine.example.com", "amtm_token");
    await api.dispatchOptions();
    await api.dispatchTask({
      goal: "写一份报告",
      request_id: "req-12345678",
      deliverable_preset: "report",
      approval_policy: "strict",
    });
    expect(
      calls.map((c) => c.url.replace("https://ametrine.example.com", "")),
    ).toEqual(["/api/mobile/dispatch-options", "/api/mobile/tasks"]);
    expect(calls[0]?.init?.method).toBe("GET");
    expect(calls[1]?.init?.method).toBe("POST");
    expect(calls[1]?.init?.body).toBe(
      JSON.stringify({
        goal: "写一份报告",
        request_id: "req-12345678",
        deliverable_preset: "report",
        approval_policy: "strict",
      }),
    );
    for (const call of calls) {
      expect((call.init?.headers as Record<string, string>).Authorization).toBe(
        "Bearer amtm_token",
      );
    }
  });

  it("uses device-token mobile memory endpoints with filters, actions and erasure", async () => {
    const calls = mockFetch({ ok: true });
    const api = createAmyApi("https://ametrine.example.com", "amtm_token");
    await api.memoryCompanions();
    await api.memoryDigest("lin");
    await api.memoryTimeline("amy", 20);
    await api.memoryItems({ status: "candidate", q: "乌龙茶", limit: 50 });
    await api.rememberMemory({ text: "喜欢乌龙茶", companion: "lin" });
    await api.acceptMemoryCandidate("m 1");
    await api.rejectMemoryCandidate("m/2");
    await api.memoryConflicts();
    await api.resolveMemoryConflict("c1", "keep_new", "新更准");
    await api.memoryFeedback("m1", "wrong", "记错了");
    await api.withholdMemory("m1");
    await api.restoreWithheldMemory("m1");
    await api.forgetMemory("m1", "用户要求");
    await api.eraseMemory("m1", "彻底删除");

    const urls = calls.map((c) =>
      c.url.replace("https://ametrine.example.com", ""),
    );
    expect(urls).toEqual([
      "/api/mobile/memory/companions",
      "/api/mobile/memory/digest?companion=lin",
      "/api/mobile/memory/timeline?companion=amy&limit=20",
      "/api/mobile/memory/items?status=candidate&q=%E4%B9%8C%E9%BE%99%E8%8C%B6&limit=50",
      "/api/mobile/memory/items",
      "/api/mobile/memory/candidates/m%201/accept",
      "/api/mobile/memory/candidates/m%2F2/reject",
      "/api/mobile/memory/conflicts",
      "/api/mobile/memory/conflicts/c1/resolve",
      "/api/mobile/memory/items/m1/feedback",
      "/api/mobile/memory/items/m1/withhold",
      "/api/mobile/memory/items/m1/restore-withheld",
      "/api/mobile/memory/items/m1?reason=%E7%94%A8%E6%88%B7%E8%A6%81%E6%B1%82",
      "/api/mobile/memory/items/m1/erase",
    ]);
    expect(calls[4]?.init?.method).toBe("POST");
    expect(calls[4]?.init?.body).toBe(
      JSON.stringify({ text: "喜欢乌龙茶", companion: "lin" }),
    );
    expect(calls[12]?.init?.method).toBe("DELETE");
    expect(calls[13]?.init?.body).toBe(
      JSON.stringify({ confirm: true, reason: "彻底删除" }),
    );
    for (const call of calls) {
      expect((call.init?.headers as Record<string, string>).Authorization).toBe(
        "Bearer amtm_token",
      );
    }
  });

  it("maps 401 to AmyUnauthorizedError and network/abort to status 0", async () => {
    mockFetch(null, 401);
    await expect(
      createAmyApi("https://ametrine.example.com", "amtm_x").me(),
    ).rejects.toBeInstanceOf(AmyUnauthorizedError);

    mockFetch(null, 409);
    await expect(
      createAmyApi("https://ametrine.example.com", "amtm_x").task("t1"),
    ).rejects.toBeInstanceOf(AmyApiError);

    globalThis.fetch = jest.fn(async () => {
      throw new Error("network down");
    }) as unknown as typeof fetch;
    await expect(
      createAmyApi("https://ametrine.example.com", "amtm_x").inbox(),
    ).rejects.toMatchObject({ status: 0 });
  });

  it("friendlyPairError explains common failures", () => {
    expect(friendlyPairError(new AmyApiError("x", 400))).toContain("无效");
    expect(friendlyPairError(new AmyApiError("x", 429))).toContain("过多");
    expect(friendlyPairError(new AmyApiError("x", 0))).toContain("无法连接");
    expect(friendlyPairError(new AmyApiError("server detail", 500))).toBe(
      "server detail",
    );
  });
});
