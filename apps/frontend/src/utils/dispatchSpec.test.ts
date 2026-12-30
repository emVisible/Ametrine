import { describe, expect, it } from "vitest";
import {
  DispatchSpecError,
  buildComposerDispatchSpec,
  buildProposalDispatchSpec,
} from "./pa";

const workspace = { id: "ws-1", name: "Alpha", archived: false };
const otherWorkspace = { id: "ws-2", name: "Beta", archived: false };

describe("buildComposerDispatchSpec", () => {
  it("uses current workspace, template, advanced settings and composer refs/attachments", () => {
    const spec = buildComposerDispatchSpec({
      goal: "  修复登录  ",
      workspace,
      templateId: "deep_research",
      contextRefs: [{ type: "file", path: "src/login.ts", label: "login.ts" }],
      attachments: [{ name: "notes.txt", text: "hello", mime_type: "text/plain", size: 5 }],
      approvalPolicy: "strict",
      dispatchMode: "existing_session",
      sessionId: "sess-1",
    });
    expect(spec.goal).toBe("修复登录");
    expect(spec.project_ref).toEqual({ project_id: "ws-1", workspace_id: "ws-1" });
    expect(spec.origin).toMatchObject({ source: "amy", workspace_id: "ws-1" });
    expect(spec.template_id).toBe("deep_research");
    expect(spec.task_profile).toBe("deep_research");
    expect(spec.dispatch_mode).toBe("existing_session");
    expect(spec.session_id).toBe("sess-1");
    expect(spec.approval_policy).toBe("strict");
    expect(spec.context_refs.map((ref) => ref.type)).toEqual(["file", "attachment"]);
  });

  it("supports empty composer context for old-message dispatch", () => {
    const spec = buildComposerDispatchSpec({
      goal: "继续处理这条消息",
      workspace,
      templateId: "standard",
      contextRefs: [],
      attachments: [],
      dispatchMode: "auto",
    });
    expect(spec.context_refs).toEqual([]);
    expect(spec.project_ref).toEqual({ project_id: "ws-1", workspace_id: "ws-1" });
  });

  it("rejects missing workspace and archived workspace", () => {
    expect(() =>
      buildComposerDispatchSpec({ goal: "x", workspace: null }),
    ).toThrowError(DispatchSpecError);
    expect(() =>
      buildComposerDispatchSpec({
        goal: "x",
        workspace: { id: "ws-archived", archived: true },
      }),
    ).toThrowError(/workspace_archived/);
  });
});

describe("buildProposalDispatchSpec", () => {
  const proposal = {
    spec: {
      title: "旧提案",
      goal: "整理报告",
      acceptance: ["有来源"],
      origin: { source: "amy", message_excerpt: "x" },
      project_ref: { project_id: "ws-1", workspace_id: "ws-1" },
      context_refs: [{ type: "file", path: "a.md", label: "a.md" }],
      template_id: "tpl-custom",
      approval_policy: "standard",
      dispatch_mode: "auto",
      budget: {},
    },
    project: { id: "ws-1", name: "Alpha" },
  };

  it("uses proposal's own workspace, refs, template and acceptance", () => {
    const spec = buildProposalDispatchSpec({
      ...proposal,
      workspaces: [workspace, otherWorkspace],
      allWorkspaces: [workspace, otherWorkspace],
      templates: [{ id: "tpl-custom" }, { id: "standard" }],
    });
    expect(spec.project_ref).toEqual({ project_id: "ws-1", workspace_id: "ws-1" });
    expect(spec.context_refs).toHaveLength(1);
    expect(spec.template_id).toBe("tpl-custom");
    expect(spec.acceptance).toEqual(["有来源"]);
    expect(spec.origin.workspace_id).toBe("ws-1");
  });

  it("never receives composer refs/attachments because it only reads proposal spec", () => {
    const spec = buildProposalDispatchSpec({
      ...proposal,
      workspaces: [workspace],
      templates: [{ id: "tpl-custom" }],
    });
    expect(spec.context_refs).toEqual([{ type: "file", path: "a.md", label: "a.md" }]);
  });

  it("throws explicit errors for missing or archived proposal workspace", () => {
    expect(() =>
      buildProposalDispatchSpec({
        ...proposal,
        workspaces: [otherWorkspace],
        allWorkspaces: [
          { ...workspace, archived: true },
          otherWorkspace,
        ],
      }),
    ).toThrowError(/workspace_archived/);
    expect(() =>
      buildProposalDispatchSpec({
        ...proposal,
        workspaces: [otherWorkspace],
        allWorkspaces: [otherWorkspace],
      }),
    ).toThrowError(/workspace_missing/);
  });

  it("falls back to standard when the proposal template was deleted", () => {
    const spec = buildProposalDispatchSpec({
      ...proposal,
      workspaces: [workspace],
      templates: [{ id: "standard" }],
    });
    expect(spec.template_id).toBe("standard");
    expect(spec.task_profile).toBe("standard");
  });
});
