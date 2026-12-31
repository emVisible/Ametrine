import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import type {
  PaBriefPreview,
  PaProjectDetail,
  PaProjectSummary,
  PaUnderstandingClaim,
} from "../../api/pa";
import { I18nCtx } from "../../i18n/context";
import { translate } from "../../i18n";
import { ProjectWorkbenchView } from "./ProjectWorkbench";

const noop = () => {};

function wrap(node: React.ReactNode) {
  return renderToStaticMarkup(
    <I18nCtx.Provider
      value={{
        lang: "zh-CN",
        setLang: () => {},
        t: (path, vars) => translate("zh-CN", path, vars),
      }}
    >
      {node}
    </I18nCtx.Provider>,
  );
}

const projects: PaProjectSummary[] = [
  {
    id: "p1",
    name: "客户机密项目",
    slug: "client-x",
    root_path: "/repo/client-x",
    state: {
      revision: 2,
      focus: "一期交付",
      open_loops: 1,
      decisions: 2,
      constraints: 1,
      pending_candidates: 1,
      updated_at: "2026-12-31T00:00:00Z",
    },
    latest_checkpoint: null,
    pending_attention_count: 0,
  },
];

const detail = {
  can_write: true,
  project: {
    id: "p1",
    name: "客户机密项目",
    slug: "client-x",
    root_path: "/repo/client-x",
    primary_session_id: "s1",
  },
  state: {
    workspace_id: "p1",
    revision: 2,
    updated_at: "2026-12-31T00:00:00Z",
    state: {
      focus: "一期交付",
      brief: "项目简报回退正文",
      decisions: [],
      constraints: [],
      open_loops: [],
      next_steps: [],
      recent_changes: [],
    },
  },
  candidates: [],
  sessions: [],
  checkpoints: [],
  tasks: [],
} as unknown as PaProjectDetail;

const brief: PaBriefPreview = {
  workspace_id: "p1",
  enabled: true,
  revision: 2,
  text: "这是从简报预览接口拿到的项目简报正文。",
  chars: 18,
  limit: 4000,
};

const claims: PaUnderstandingClaim[] = [
  {
    id: "c1",
    workspace_id: "p1",
    kind: "domain_rule",
    text: "客户要求所有交付物带水印",
    scope: { type: "topic", value: "交付规范" },
    evidence: [{ type: "note", note: "客户邮件 2026-12-20" }],
    depends_on: [],
    status: "active",
    verification: "verified",
    stale: false,
    origin: "manual",
    created_at: "2026-12-31T00:00:00Z",
    updated_at: "2026-12-31T00:00:00Z",
  },
  {
    id: "c2",
    workspace_id: "p1",
    kind: "gotcha",
    text: "候选里的旧交付日期",
    scope: { type: "topic", value: "排期" },
    evidence: [{ type: "note", note: "会议纪要" }],
    depends_on: [],
    status: "candidate",
    verification: "inferred",
    stale: false,
    origin: "llm",
  },
  {
    id: "c3",
    workspace_id: "p1",
    kind: "invariant",
    text: "已过期的预算约束",
    scope: { type: "topic", value: "预算" },
    evidence: [{ type: "file", path: "docs/budget.md" }],
    depends_on: [{ path: "docs/budget.md", sha256: "abc" }],
    status: "active",
    verification: "evidenced",
    stale: true,
    stale_reason: "file_changed:docs/budget.md",
    origin: "manual",
  },
];

describe("ProjectWorkbenchView", () => {
  it("renders projects, brief, understanding cards, evidence and actions", () => {
    const html = wrap(
      <ProjectWorkbenchView
        projects={projects}
        selectedId="p1"
        onSelectProject={noop}
        detail={detail}
        brief={brief}
        understandings={claims}
        materials={[
          { name: "contract.pdf", path: "contract.pdf", kind: "file" },
          { name: "docs", path: "docs", kind: "dir" },
        ]}
        onRefresh={noop}
        onSync={noop}
        onToggleBrief={noop}
        onOpenShare={noop}
        onAskAmy={noop}
        onDraft={noop}
        onOpenBuild={noop}
        onAddUnderstanding={noop}
        onConfirmUnderstanding={noop}
        onRejectUnderstanding={noop}
        onVerifyUnderstanding={noop}
        onRetractUnderstanding={noop}
        onSupersedeUnderstanding={noop}
        onDistillUnderstanding={noop}
      />,
    );
    expect(html).toContain("项目工作台");
    expect(html).toContain("客户机密项目");
    expect(html).toContain("这是从简报预览接口拿到的项目简报正文。");
    expect(html).toContain("客户要求所有交付物带水印");
    expect(html).toContain("依据：客户邮件 2026-12-20");
    expect(html).toContain("候选里的旧交付日期");
    expect(html).toContain("已过期的预算约束");
    expect(html).toContain("file_changed:docs/budget.md");
    expect(html).toContain("基于理解起草");
    expect(html).toContain("加密共享快照");
    expect(html).toContain("新增理解卡");
    expect(html).toContain("contract.pdf");
    expect(html).toContain("在 Build 中打开");
  });

  it("disables drafting when only candidate or stale claims exist", () => {
    const html = wrap(
      <ProjectWorkbenchView
        projects={projects}
        selectedId="p1"
        onSelectProject={noop}
        detail={detail}
        brief={brief}
        understandings={[claims[1]!, claims[2]!]}
        materials={[]}
        onDraft={noop}
        onOpenShare={noop}
      />,
    );
    expect(html).toContain("基于理解起草");
    expect(html).toContain("先确认至少一条未过期的理解，再起草");
    expect(html).toContain("尚未读取到文件");
  });

  it("renders the empty-selection state when no project is selected", () => {
    const html = wrap(
      <ProjectWorkbenchView
        projects={[]}
        selectedId={null}
        onSelectProject={noop}
        understandings={[]}
        materials={[]}
      />,
    );
    expect(html).toContain("从左侧选择一个项目开始");
    expect(html).toContain("还没有项目");
  });
});
