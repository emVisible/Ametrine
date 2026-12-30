import { afterEach, describe, expect, it, vi } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import SettingsPage from "./Settings";
import { resolveSettingsTab } from "../utils/settings";
import { I18nCtx } from "../i18n/context";
import { translate } from "../i18n";
import useAuthStore from "../stores/useAuthStore";
import type { CurrentUser, User } from "../types/user";

const fixture = vi.hoisted(() => ({
  preferences: {} as Record<string, unknown>,
  currentUser: {
    id: 1,
    name: "Thawn",
    email: "thawn@example.com",
    tenant_mode: "personal",
    permissions: [],
    daily_token_used: 0,
    daily_token_limit: 1000,
    monthly_token_used: 0,
    monthly_token_limit: 10000,
    daily_unlimited: false,
    monthly_unlimited: false,
  } as CurrentUser,
  user: {
    id: 1,
    name: "Thawn",
    email: "thawn@example.com",
    avatar_url: null,
    is_active: true,
    role_id: 1,
    tenant_id: 1,
    preferences: {},
    system_prompt: null,
    daily_token_used: 0,
    daily_token_limit: 1000,
    monthly_token_used: 0,
    monthly_token_limit: 10000,
    total_token_used: 0,
    created_at: "2026-12-01T00:00:00Z",
    last_login_at: null,
  } as User,
}));

vi.mock("../stores/devicePrefs", () => {
  const state = { voiceInput: false, setVoiceInput: vi.fn() };
  return {
    speechRecognitionAvailable: () => true,
    useDevicePrefs: (selector: (s: typeof state) => unknown) => selector(state),
  };
});

vi.mock("@tanstack/react-query", async (importOriginal) => {
  const actual =
    await importOriginal<typeof import("@tanstack/react-query")>();
  return {
    ...actual,
    useQuery: (options: { queryKey?: unknown[] }) => {
      if (options.queryKey?.[0] === "user") {
        return {
          data: { ...fixture.user, preferences: fixture.preferences },
          isLoading: false,
        };
      }
      if (options.queryKey?.[0] === "currentUser") {
        return { data: fixture.currentUser, isLoading: false };
      }
      return { data: undefined, isLoading: false };
    },
    useMutation: () => ({
      mutate: vi.fn(),
      isPending: false,
      isSuccess: false,
    }),
  };
});

function renderSettings(
  preferences: Record<string, unknown> = {},
  initialEntry = "/settings",
) {
  fixture.preferences = preferences;
  useAuthStore.setState({
    user: fixture.currentUser,
    token: "token",
    isAuthenticated: true,
  });
  const client = new QueryClient();
  return renderToStaticMarkup(
    <MemoryRouter initialEntries={[initialEntry]}>
      <QueryClientProvider client={client}>
        <I18nCtx.Provider
          value={{
            lang: "zh-CN",
            setLang: () => {},
            t: (key, vars) => translate("zh-CN", key, vars),
          }}
        >
          <SettingsPage />
        </I18nCtx.Provider>
      </QueryClientProvider>
    </MemoryRouter>,
  );
}

afterEach(() => {
  useAuthStore.setState({ user: null, token: null, isAuthenticated: false });
});

describe("SettingsPage", () => {
  it("merges mobile devices and device capabilities into one tab", () => {
    const html = renderSettings();
    expect(html).toContain("设备与能力");
    expect(html).not.toContain("移动设备");
    expect(html).toContain("偏好设置");
  });

  it("shows the agent kernel tab only to admins", () => {
    const nonAdmin = renderSettings();
    expect(nonAdmin).not.toContain("Agent 内核");
    fixture.currentUser.permissions = ["admin"];
    try {
      const admin = renderSettings();
      expect(admin).toContain("Agent 内核");
    } finally {
      fixture.currentUser.permissions = [];
    }
  });

  it("restores the active tab from ?tab= and falls back on invalid or unauthorized tabs", () => {
    expect(
      resolveSettingsTab("share", { isAdmin: false, hasTenantGovernance: false }),
    ).toBe("share");
    expect(
      resolveSettingsTab("kernel", { isAdmin: false, hasTenantGovernance: false }),
    ).toBe("general");
    expect(
      resolveSettingsTab("kernel", { isAdmin: true, hasTenantGovernance: false }),
    ).toBe("kernel");
    expect(
      resolveSettingsTab("access", { isAdmin: false, hasTenantGovernance: true }),
    ).toBe("access");
    expect(
      resolveSettingsTab("bogus", { isAdmin: true, hasTenantGovernance: true }),
    ).toBe("general");

    const shareHtml = renderSettings({}, "/settings?tab=share");
    const selected = shareHtml.match(
      /<button[^>]*aria-selected="true"[^>]*>([^<]*)<\/button>/,
    );
    expect(selected?.[1]).toContain("跨租户共享");

    const deniedHtml = renderSettings({}, "/settings?tab=kernel");
    expect(deniedHtml).not.toContain("Agent 内核");
  });

  it("defaults every memory preference switch to on", () => {
    const html = renderSettings();
    const start = html.indexOf("记忆偏好");
    expect(start).toBeGreaterThan(-1);
    const memorySection = html.slice(start);
    expect(memorySection).toContain("启用语义向量召回");
    expect(memorySection).toContain("允许远端嵌入 Provider");
    const switches =
      memorySection.match(/role="switch" aria-checked="(true|false)"/g) ?? [];
    expect(switches).toHaveLength(6);
    expect(switches.every((item) => item.includes('aria-checked="true"'))).toBe(
      true,
    );
  });

  it("keeps explicit stored memory preferences instead of overriding them", () => {
    const html = renderSettings({
      memory: { semantic_recall: false, remote_embedding_allowed: false },
    });
    const start = html.indexOf("记忆偏好");
    const memorySection = html.slice(start);
    expect(memorySection).not.toContain("允许远端嵌入 Provider");
    expect(memorySection).toMatch(/role="switch" aria-checked="false"/);
  });
});
