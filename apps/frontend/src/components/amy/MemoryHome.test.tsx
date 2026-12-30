import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router";
import { I18nCtx } from "../../i18n/context";
import { translate } from "../../i18n";
import type { MemoryCard, MemoryConflict } from "../../api/personal";
import { ConflictCard, MemoryHome, MemoryRow } from "./MemoryHome";

function wrap(node: React.ReactNode) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity } },
  });
  return renderToStaticMarkup(
    <MemoryRouter>
      <QueryClientProvider client={client}>
        <I18nCtx.Provider
          value={{
            lang: "zh-CN",
            setLang: () => {},
            t: (path, vars) => translate("zh-CN", path, vars),
          }}
        >
          {node}
        </I18nCtx.Provider>
      </QueryClientProvider>
    </MemoryRouter>,
  );
}

function memory(overrides: Partial<MemoryCard> = {}): MemoryCard {
  return {
    id: "m1",
    space: "user_core",
    memory_type: "preference",
    status: "active",
    review_status: "auto_accepted",
    origin: "inferred",
    title: "",
    text: "偏好简洁回答",
    summary: "",
    evidence: [
      {
        source_kind: "message",
        source_id: "msg-1",
        quote: "以后简洁回答",
      },
    ],
    confidence: 0.9,
    importance: 0.8,
    decay_class: "preference",
    use_count: 0,
    cited_count: 0,
    pinned: false,
    certified: false,
    version: 1,
    created_at: "2026-12-28T10:00:00+00:00",
    updated_at: "2026-12-28T10:00:00+00:00",
    ...overrides,
  };
}

const noopAction = { mutate: () => {}, isPending: false };

function renderRow(item: MemoryCard, editing = false) {
  return wrap(
    <MemoryRow
      item={item}
      mutation={noopAction}
      editing={editing}
      editText={item.text}
      spaceLabel="个人核心"
      onEdit={() => {}}
      onEditText={() => {}}
      onSave={() => {}}
      onCancel={() => {}}
    />,
  );
}

describe("MemoryHome", () => {
  it("keeps a lean memory workspace: toolbar, views and digest only", () => {
    const html = wrap(<MemoryHome />);
    expect(html).toContain("记一条");
    expect(html).toContain("角色与设置");
    expect(html).toContain("全部记忆");
    expect(html).toContain("待审阅");
    expect(html).toContain("时间线");
    expect(html).toContain("关系与核心摘要");
    expect(html).toContain("搜索记忆正文");
    expect(html).toContain("xl:grid-cols-[minmax(0,1fr)_20rem]");
  });

  it("does not keep low-frequency management, maintenance or migration panels in memory", () => {
    const html = wrap(<MemoryHome />);
    expect(html).not.toContain("新建角色");
    expect(html).not.toContain("新角色名字");
    expect(html).not.toContain("自动维护");
    expect(html).not.toContain("后台任务");
    expect(html).not.toContain("数据与迁移");
  });

  it("does not render the add form inline before opening the modal", () => {
    const html = wrap(<MemoryHome />);
    expect(html).not.toContain("记一句稳定的偏好、约定或重要事实…");
  });

  it("renders a calm active row with secondary actions folded behind More", () => {
    const html = renderRow(memory());
    expect(html).toContain("偏好");
    expect(html).toContain("个人核心");
    expect(html).toContain("偏好简洁回答");
    expect(html).toContain("编辑");
    expect(html).toContain("有用");
    expect(html).toContain("记错了");
    expect(html).toContain("更多");
    expect(html).toContain("证据来源 · 1");
    expect(html).not.toContain("暂不提及");
    expect(html).not.toContain("忘记");
  });

  it("makes candidate review state and deadline explicit", () => {
    const pending = renderRow(
      memory({ status: "candidate", review_status: "pending", memory_type: "decision" }),
    );
    expect(pending).toContain("决定");
    expect(pending).toContain("待确认");
    expect(pending).toContain("需要你确认");
    expect(pending).toContain("收录");
    expect(renderRow(memory({ status: "candidate", text: "待收录" }), true)).toContain(
      "保存并收录",
    );

    const scheduled = renderRow(
      memory({
        status: "candidate",
        review_status: "pending",
        auto_accept_at: "2026-12-31T18:58:57+00:00",
      }),
    );
    expect(scheduled).toContain("自动收录");
    expect(scheduled).not.toContain("需要你确认");
  });

  it("labels inferred and untrusted memory sources honestly", () => {
    const caution = renderRow(memory({ trust_level: "caution", tainted: false }));
    expect(caution).toContain("推断来源");
    expect(caution).not.toContain("不进入上下文");
    const untrusted = renderRow(memory({ trust_level: "untrusted", tainted: true }));
    expect(untrusted).toContain("外部/导入 · 不进入上下文");
  });

  it("uses readable labels for conflict resolution", () => {
    const conflict: MemoryConflict = {
      id: "c1",
      items: [
        memory({ id: "old", text: "旧值", memory_type: "fact" }),
        memory({ id: "new", text: "新值", memory_type: "fact", updated_at: "2026-12-28T11:00:00+00:00" }),
      ],
    };
    const html = wrap(
      <ConflictCard
        conflict={conflict}
        resolve={{ mutate: () => {}, isPending: false }}
        spaceLabel={() => "个人核心"}
      />,
    );
    expect(html).toContain("保留较新");
    expect(html).toContain("保留较旧");
    expect(html).toContain("两条都保留");
    expect(html).toContain("全部拒绝");
    expect(html).not.toContain("· new");
    expect(html).not.toContain("· old");
  });
});
