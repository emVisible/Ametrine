// src/api/chat.test.ts
import { describe, expect, it, vi } from "vitest";

// chat.ts 经 useAuthStore 间接需要 localStorage（persist 中间件）
const backing = new Map<string, string>();
vi.stubGlobal("localStorage", {
  getItem: (k: string) => backing.get(k) ?? null,
  setItem: (k: string, v: string) => void backing.set(k, String(v)),
  removeItem: (k: string) => void backing.delete(k),
  clear: () => backing.clear(),
  key: () => null,
  length: 0,
});

const {
  describeStatus,
  buildCrossBaseSources,
  parseDataLine,
  readStream,
  errorMessageFromPayload,
} = await import("./chat");
const { streamChat, streamRAG } = await import("./chat");
const { setLang, translate } = await import("../i18n");
import type { MsgKey } from "../i18n";

// 这些文案是失败时用户唯一能看到的指引，回退成「HTTP 500」等于把人推进黑箱。
// 断言写成「等于当前语言里的那条字典项」，所以两种语言都必须各自有一条可行动的指引。
const MAP: Record<number, MsgKey> = {
  400: "errors.badRequest",
  401: "errors.unauthorized",
  403: "errors.forbidden",
  404: "errors.notFound",
  500: "errors.serverError",
  502: "errors.unavailable",
  504: "errors.unavailable",
};

for (const lang of ["zh-CN", "en"] as const) {
  describe.each(Object.entries(MAP))(`describeStatus / ${lang} %s`, (status, key) => {
    it(`给出「${key}」而不是裸状态码`, () => {
      setLang(lang);
      expect(describeStatus(Number(status))).toBe(translate(lang, key));
      expect(describeStatus(Number(status))).not.toContain(String(status));
    });
  });
}

it("未知状态码至少带上状态码本身", () => {
  setLang("zh-CN");
  expect(describeStatus(418)).toContain("418");
});

describe("后端错误文案透出", () => {
  it("从标准信封 / detail / 嵌套 error 里取 message", () => {
    expect(
      errorMessageFromPayload({
        code: 503,
        message: "当前是远端推理模式，但角色「llm」还没有绑定模型。",
        data: null,
      }),
    ).toContain("角色「llm」还没有绑定模型");
    expect(errorMessageFromPayload({ detail: "该会话不属于当前用户" })).toBe(
      "该会话不属于当前用户",
    );
    expect(errorMessageFromPayload({ error: { message: "rate limited" } })).toBe(
      "rate limited",
    );
    expect(errorMessageFromPayload({ message: "  " })).toBeNull();
    expect(errorMessageFromPayload(null)).toBeNull();
  });

  function failedResponse(status: number, body: unknown): Response {
    return {
      ok: false,
      status,
      text: async () => (typeof body === "string" ? body : JSON.stringify(body)),
    } as unknown as Response;
  }

  it("streamChat 非 2xx 时优先展示后端给的可行动原因，而不是通用不可用提示", async () => {
    setLang("zh-CN");
    const underlying = globalThis.fetch;
    const reason =
      "Provider「Opencode」限流或额度不足（HTTP 429）；约 1 小时后可重试：FreeUsageLimitError";
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => failedResponse(429, { code: 429, message: reason, data: null })),
    );
    let failure = "";
    try {
      await streamChat(
        { prompt: "hi", chat_history: [] },
        () => {},
        () => {},
        (e) => {
          failure = e.message;
        },
      );
    } finally {
      vi.stubGlobal("fetch", underlying);
    }
    expect(failure).toBe(reason);
    expect(failure).not.toBe(translate("zh-CN", "errors.unavailable"));
  });

  it("streamChat 把会话 id 一并发给后端（OpenCode Go 的 x-opencode-session 来源）", async () => {
    setLang("zh-CN");
    const underlying = globalThis.fetch;
    let sentBody = "";
    try {
      vi.stubGlobal(
        "fetch",
        vi.fn(async (_url: string, init?: RequestInit) => {
          sentBody = String(init?.body ?? "");
          return failedResponse(503, { code: 503, message: "stop here", data: null });
        }),
      );
      await streamChat(
        { prompt: "hi", chat_history: [], session_id: "conv-abc-123" },
        () => {},
        () => {},
        () => {},
      );
    } finally {
      vi.stubGlobal("fetch", underlying);
    }
    expect(JSON.parse(sentBody)).toMatchObject({
      prompt: "hi",
      session_id: "conv-abc-123",
    });
  });

  it("streamRAG 同样透出 503 的后端说明；没有 body 时才退回状态码文案", async () => {
    setLang("zh-CN");
    const underlying = globalThis.fetch;
    try {
      vi.stubGlobal(
        "fetch",
        vi.fn(async () =>
          failedResponse(503, {
            code: 503,
            message: "当前是远端推理模式，但角色「embedding」还没有绑定模型。",
            data: null,
          }),
        ),
      );
      let failure = "";
      await streamRAG(
        { prompt: "hi", chat_history: [], database_name: "d", collection_name: "c" },
        () => {},
        () => {},
        (e) => {
          failure = e.message;
        },
      );
      expect(failure).toContain("角色「embedding」还没有绑定模型");

      vi.stubGlobal("fetch", vi.fn(async () => failedResponse(502, "<html>bad gateway</html>")));
      let fallback = "";
      await streamRAG(
        { prompt: "hi", chat_history: [], database_name: "d", collection_name: "c" },
        () => {},
        () => {},
        (e) => {
          fallback = e.message;
        },
      );
      expect(fallback).toBe(translate("zh-CN", "errors.unavailable"));
    } finally {
      vi.stubGlobal("fetch", underlying);
    }
  });
});

// 跨库检索的 sources 是「用户可读的库 × 它们的集合」摊平结果。
// 它决定了后端是否走多路召回，也决定了会不会撞到 embedding 模型守卫，
// 所以这条映射必须是可测的纯函数，而不是藏在组件里靠视口去猜。
describe("buildCrossBaseSources", () => {
  const map = (entries: [number, { name: string }[]][]) =>
    new Map<number, { name: string }[]>(entries);

  it("多个库与集合时全部摊平成 sources", () => {
    const dbs = [
      { id: 7, name: "fffff" },
      { id: 10, name: "middle" },
    ];
    const cols = map([
      [7, [{ name: "a" }, { name: "aaa" }]],
      [10, [{ name: "core" }]],
    ]);
    expect(buildCrossBaseSources(dbs, cols)).toEqual([
      { database_name: "fffff", collection_name: "a" },
      { database_name: "fffff", collection_name: "aaa" },
      { database_name: "middle", collection_name: "core" },
    ]);
  });

  it("只有一路可选时返回 undefined —— 后端因此走原来的单库标量路径", () => {
    const dbs = [{ id: 10, name: "middle" }];
    const cols = map([[10, [{ name: "core" }]]]);
    expect(buildCrossBaseSources(dbs, cols)).toBeUndefined();
  });

  it("可读的库没有集合时不会凭空造出来源", () => {
    const dbs = [{ id: 1, name: "empty" }];
    expect(buildCrossBaseSources(dbs, map([]))).toBeUndefined();
  });

  it("集合缺失的库被跳过，不会留下 collection_name: undefined", () => {
    const dbs = [
      { id: 1, name: "nocols" },
      { id: 2, name: "has" },
    ];
    const cols = map([[2, [{ name: "c1" }, { name: "c2" }]]]);
    expect(buildCrossBaseSources(dbs, cols)).toEqual([
      { database_name: "has", collection_name: "c1" },
      { database_name: "has", collection_name: "c2" },
    ]);
  });
});

// 推理流的三种结局必须互斥。这一组不是假想：实测遇到过 gemma worker 触发
// `CUDA error: device-side assert triggered` 后进入 sticky 状态，此后每次
// /api/llm/rag 都是 HTTP 200 + 一个字节都没有 —— 旧实现把它读成「回答成功但为空」，
// 于是界面留下一条看起来正常的人形空白气泡。
describe("parseDataLine", () => {
  it("后端的 error 行是错误，不是一段内容", () => {
    expect(parseDataLine('{"error": "生成中断（错误编号 a1b2c3d4），这条请求请重试"}')).toEqual({
      kind: "error",
      message: "生成中断（错误编号 a1b2c3d4），这条请求请重试",
    });
  });

  it("SSE 帧与 NDJSON 行、字符串与 content 对象都能解出 token", () => {
    expect(parseDataLine('data: "Kubernetes"')).toEqual({ kind: "token", text: "Kubernetes" });
    expect(parseDataLine('{"content": "服务"}')).toEqual({ kind: "token", text: "服务" });
    expect(parseDataLine("普通文本")).toEqual({ kind: "token", text: "普通文本" });
  });

  it("空行、注释与 [DONE] 不产出任何事件", () => {
    expect(parseDataLine("")).toBeNull();
    expect(parseDataLine(": keep-alive")).toBeNull();
    expect(parseDataLine("data: [DONE]")).toBeNull();
    // 既没有 error 也没有 content 的元数据行不该被当成一个字
    expect(parseDataLine('{"references": []}')).toBeNull();
  });
});

describe("readStream", () => {
  // null 表示连接在那里异常中断（fetch 的 reader 会直接抛）
  function fake(chunks: (string | null)[]): Response {
    const queue = [...chunks];
    return {
      body: {
        getReader: () => ({
          read: async () => {
            const c = queue.shift();
            if (c === undefined) return { done: true, value: undefined };
            if (c === null) throw new TypeError("network failure");
            // 后端每块都是 `dumps(...) + "\n"`：行分隔符是流格式的一部分，
            // 少写一条换行就会把两块并成一行 JSON 解析失败、按纯文本发出去。
            const line = c.endsWith("\n") ? c : `${c}\n`;
            return { done: false, value: new TextEncoder().encode(line) };
          },
        }),
      },
    } as unknown as Response;
  }

  async function run(chunks: (string | null)[]) {
    setLang("zh-CN");
    const text: string[] = [];
    let completed = 0;
    let failure = "";
    await readStream(
      fake(chunks),
      (t) => text.push(t),
      () => {
        completed += 1;
      },
      (e) => {
        failure = e.message;
      },
    );
    return { text: text.join(""), completed, failure };
  }

  it("正常内容有 token：只走 onComplete", async () => {
    const r = await run(['"a"', '{"content":"b"}', "[DONE]\n"]);
    expect(r).toEqual({ text: "ab", completed: 1, failure: "" });
  });

  it("流里出现 error 行：走 onError，且不再报完成", async () => {
    const r = await run(['"前半句"', '{"error":"生成中断（错误编号 x1），这条请求请重试"}\n']);
    expect(r.text).toBe("前半句");
    expect(r.completed).toBe(0);
    expect(r.failure).toContain("生成中断");
  });

  it("200 却一个 token 都没有：这是失败，不是空回答", async () => {
    const r = await run([""]);
    expect(r.completed).toBe(0);
    expect(r.failure).toBe(translate("zh-CN", "errors.emptyStream"));
  });

  it("连接异常中断：报读流失败，而不是静默完成", async () => {
    const r = await run(['"半句"', null]);
    expect(r.completed).toBe(0);
    expect(r.failure).toBe("network failure");
  });
});
