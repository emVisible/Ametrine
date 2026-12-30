import { afterEach, describe, expect, it, vi } from "vitest";
import type { ApiError as ApiErrorType } from "./client";

const backing = new Map<string, string>();
vi.stubGlobal("localStorage", {
  getItem: (k: string) => backing.get(k) ?? null,
  setItem: (k: string, v: string) => void backing.set(k, String(v)),
  removeItem: (k: string) => void backing.delete(k),
  clear: () => backing.clear(),
  key: () => null,
  length: 0,
});

const { apiClient, apiClientBlob, ApiError, UnauthorizedError } = await import("./client");
const useAuthStore = (await import("../stores/useAuthStore")).default;
const originalFetch = globalThis.fetch;

afterEach(() => {
  vi.stubGlobal("fetch", originalFetch);
  useAuthStore.getState().logout();
});

function mockResponse(status: number, body: string | object) {
  const text = typeof body === "string" ? body : JSON.stringify(body);
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => ({
      ok: status >= 200 && status < 300,
      status,
      text: async () => text,
      json: async () => JSON.parse(text),
      blob: async () => new Blob([text]),
    })),
  );
}

describe("apiClient structured errors", () => {
  it("unwraps success envelope data", async () => {
    mockResponse(200, { code: 0, message: "ok", data: { value: 42 } });
    await expect(apiClient<{ value: number }>("/demo")).resolves.toEqual({ value: 42 });
  });

  it("throws ApiError with status and FastAPI detail", async () => {
    mockResponse(404, { detail: "模板不存在" });
    const error = (await apiClient("/demo").catch((e) => e)) as ApiErrorType;
    expect(error).toBeInstanceOf(ApiError);
    expect(error.status).toBe(404);
    expect(error.message).toBe("模板不存在");
    expect(error.detail).toBe("模板不存在");
    expect(error.code).toBeUndefined();
  });

  it("keeps string code and structured detail from server envelope", async () => {
    mockResponse(422, {
      code: "TEMPLATE_INVALID",
      message: "参数无效",
      detail: { field: "name" },
    });
    const error = (await apiClient("/demo").catch((e) => e)) as ApiErrorType;
    expect(error).toBeInstanceOf(ApiError);
    expect(error.status).toBe(422);
    expect(error.code).toBe("TEMPLATE_INVALID");
    expect(error.message).toBe("参数无效");
    expect(error.detail).toEqual({ field: "name" });
  });

  it("parses plain-text and empty error bodies", async () => {
    mockResponse(500, "boom");
    const plain = (await apiClient("/demo").catch((e) => e)) as ApiErrorType;
    expect(plain).toBeInstanceOf(ApiError);
    expect(plain.status).toBe(500);
    expect(plain.message).toBe("boom");

    mockResponse(503, "");
    const empty = (await apiClient("/demo").catch((e) => e)) as ApiErrorType;
    expect(empty).toBeInstanceOf(ApiError);
    expect(empty.status).toBe(503);
    expect(empty.message.length).toBeGreaterThan(0);
  });

  it("keeps 401 session expiry behavior and preserveSession ApiError", async () => {
    useAuthStore.getState().login({ token: "user-jwt", user: { id: 1 } as never });
    mockResponse(401, { detail: "token expired" });
    await expect(apiClient("/demo")).rejects.toBeInstanceOf(UnauthorizedError);
    expect(useAuthStore.getState().token).toBeNull();

    useAuthStore.getState().login({ token: "user-jwt", user: { id: 1 } as never });
    mockResponse(401, { message: "离线授权包已失效", data: null });
    const preserved = (await apiClient("/demo", { preserveSession: true }).catch((e) => e)) as ApiErrorType;
    expect(preserved).toBeInstanceOf(ApiError);
    expect(preserved.status).toBe(401);
    expect(preserved.message).toBe("离线授权包已失效");
    expect(useAuthStore.getState().token).toBe("user-jwt");
  });

  it("apiClientBlob uses ApiError with status for non-2xx", async () => {
    mockResponse(501, { detail: "当前环境无法打开系统文件夹选择器" });
    const error = (await apiClientBlob("/demo").catch((e) => e)) as ApiErrorType;
    expect(error).toBeInstanceOf(ApiError);
    expect(error.status).toBe(501);
    expect(error.message).toBe("当前环境无法打开系统文件夹选择器");
  });
});
