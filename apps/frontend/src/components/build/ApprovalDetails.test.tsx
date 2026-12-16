import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { ApprovalDetails } from "./ApprovalDetails";
import {
  approvalArgumentEntries,
  hasApprovalDetails,
} from "./approvalFormat";

const t = (path: string) => path;

describe("ApprovalDetails", () => {
  it("bash 审批展示真实 command 与 workdir", () => {
    const details = {
      name: "bash",
      requested_mode: "danger-full-access",
      arguments: { command: "rm -rf build && npm run build", workdir: "/workspace/ws" },
    };
    const html = renderToStaticMarkup(<ApprovalDetails details={details} t={t} />);
    expect(html).toContain("rm -rf build &amp;&amp; npm run build");
    expect(html).toContain("/workspace/ws");
    expect(html).toContain("command");
    expect(html).toContain("workdir");
    expect(html).toContain("build.approvalAction");
  });

  it("write 审批展示 file_path 与内容摘要", () => {
    const details = {
      name: "write",
      arguments: { file_path: "/workspace/src/a.ts", content: "hello world" },
    };
    const html = renderToStaticMarkup(<ApprovalDetails details={details} t={t} />);
    expect(html).toContain("/workspace/src/a.ts");
    expect(html).toContain("hello world");
    expect(html).toContain("file_path");
  });

  it("缺少 details 时不能允许一次", () => {
    expect(hasApprovalDetails({ raw: {}, toolName: "bash" })).toBe(false);
    expect(hasApprovalDetails({ details: {} })).toBe(false);
    expect(
      hasApprovalDetails({
        details: { name: "bash", arguments: { command: "ls" } },
      }),
    ).toBe(true);
  });

  it("其它字段合并到 arguments，非对象参数原样展示", () => {
    const entries = approvalArgumentEntries({ command: "ls", timeout: 30 });
    expect(entries.find((item) => item.label === "command")?.value).toBe("ls");
    expect(
      entries.find((item) => item.label === "arguments")?.value,
    ).toContain('"timeout": 30');
    expect(approvalArgumentEntries("raw text")[0]).toEqual({
      label: "arguments",
      value: "raw text",
    });
  });
});
