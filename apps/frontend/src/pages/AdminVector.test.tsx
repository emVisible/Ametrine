import { afterEach, describe, expect, it, vi } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter, Route, Routes } from "react-router";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import AdminVectorPage from "./AdminVector";
import { I18nCtx } from "../i18n/context";
import { translate } from "../i18n";
import useAuthStore from "../stores/useAuthStore";
import type { CurrentUser } from "../types/user";

const admin = {
  id: 1,
  name: "Admin",
  email: "admin@example.com",
  permissions: ["admin"],
  tenant_mode: "personal",
  daily_token_used: 0,
  daily_token_limit: 1000,
  monthly_token_used: 0,
  monthly_token_limit: 10000,
  daily_unlimited: false,
  monthly_unlimited: false,
} as CurrentUser;

const database = { id: 1, name: "game", description: "Game KB" };
const collection = {
  id: 2,
  name: "test",
  database_id: 1,
  can_write: true,
  can_manage: true,
};
const doc = {
  id: 10,
  title: "guide.md",
  uploader: "Admin",
  collection_id: 2,
  doc_group_id: "guide",
  version_label: "v2",
  status: "active" as const,
  domain: "engineering",
  language: "zh",
  created_at: "2026-12-29T00:00:00Z",
  source_available: true,
  can_write: true,
  can_manage: true,
  meta: { index_status: "indexed" as const, chunk_count: 1 },
};

vi.mock("@tanstack/react-query", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@tanstack/react-query")>();
  return {
    ...actual,
    useQuery: (options: { queryKey?: unknown[] }) => {
      const key = options.queryKey ?? [];
      if (key[0] === "currentUser") return { data: admin, isLoading: false };
      if (key[0] === "knowledge" && key[1] === "databases")
        return { data: [database], isLoading: false };
      if (key[0] === "knowledge" && key[1] === "collections")
        return { data: [collection], isLoading: false };
      if (key[0] === "knowledge" && key[1] === "documents")
        return { data: [doc], isLoading: false };
      if (key[0] === "knowledge" && key[1] === "chunk-stats")
        return { data: { "10": { total: 1, enabled: 1 } }, isLoading: false };
      if (key[0] === "knowledge" && key[1] === "kb-jobs")
        return {
          data: [
            {
              id: "job-1",
              status: "pending",
              job_type: "upload",
              collection_id: 2,
              filename: "guide.md",
              attempts: 0,
              max_attempts: 3,
            },
          ],
          isLoading: false,
        };
      if (key[0] === "knowledge" && key[1] === "kb-reviews")
        return {
          data: [
            {
              id: "rev-1",
              collection_id: 2,
              document_id: "10",
              document_title: "guide.md",
              matched_document_id: "9",
              matched_document_title: "guide-old.md",
              kind: "version_conflict",
              score: 0.91,
              status: "pending",
            },
          ],
          isLoading: false,
        };
      return { data: undefined, isLoading: false };
    },
    useMutation: () => ({ mutate: vi.fn(), isPending: false }),
  };
});

function renderPage() {
  useAuthStore.setState({ user: admin, token: "t", isAuthenticated: true });
  return renderToStaticMarkup(
    <MemoryRouter initialEntries={["/admin/vector/1/2"]}>
      <QueryClientProvider client={new QueryClient()}>
        <I18nCtx.Provider
          value={{
            lang: "zh-CN",
            setLang: () => {},
            t: (key, vars) => translate("zh-CN", key, vars),
          }}
        >
          <Routes>
            <Route path="/admin/vector/:dbId/:colId" element={<AdminVectorPage />} />
          </Routes>
        </I18nCtx.Provider>
      </QueryClientProvider>
    </MemoryRouter>,
  );
}

afterEach(() => {
  useAuthStore.setState({ user: null, token: null, isAuthenticated: false });
});

describe("AdminVector governance UI", () => {
  it("renders metadata/version actions, status badge, jobs and review queue", () => {
    const html = renderPage();
    expect(html).toContain("检索预览");
    expect(html).toContain("guide.md");
    expect(html).toContain("v2");
    expect(html).toContain("元数据/版本");
    expect(html).toContain("重建索引");
    expect(html).toContain("入库任务");
    expect(html).toContain("上传");
    expect(html).toContain("重复与冲突审阅");
    expect(html).toContain("版本冲突");
    expect(html).toContain("guide-old.md");
    expect(html).toContain("忽略");
    expect(html).toContain("替代");
  });
});
