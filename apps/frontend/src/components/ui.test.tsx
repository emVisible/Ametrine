import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { Tabs } from "./ui";

describe("Tabs", () => {
  it("renders trailing tabs after the main group with a separator", () => {
    const html = renderToStaticMarkup(
      <Tabs
        value="workflow"
        onChange={() => {}}
        ariaLabel="Isla views"
        items={[
          { key: "workflow", label: "工作流" },
          { key: "memory", label: "记忆" },
          { key: "workbench", label: "工作台" },
        ]}
        trailing={[{ key: "system", label: "系统" }]}
      />,
    );

    expect(html).toContain('role="tablist"');
    expect(html).toContain('aria-label="Isla views"');
    expect(html.match(/role="tab"/g)).toHaveLength(4);

    const workflow = html.indexOf("工作流");
    const memory = html.indexOf("记忆");
    const workbench = html.indexOf("工作台");
    const system = html.indexOf("系统");
    expect(workflow).toBeGreaterThan(-1);
    expect(workflow).toBeLessThan(memory);
    expect(memory).toBeLessThan(workbench);
    expect(workbench).toBeLessThan(system);

    const separator = html.indexOf('aria-hidden="true"');
    expect(separator).toBeGreaterThan(workbench);
    expect(separator).toBeLessThan(system);
  });

  it("marks the active trailing tab selected and keeps roving tabindex in document order", () => {
    const html = renderToStaticMarkup(
      <Tabs
        value="system"
        onChange={() => {}}
        items={[
          { key: "workflow", label: "工作流" },
          { key: "workbench", label: "工作台" },
        ]}
        trailing={[{ key: "system", label: "系统" }]}
      />,
    );

    const systemSelected = html.match(
      /<button[^>]*aria-selected="true"[^>]*>系统<\/button>/,
    );
    expect(systemSelected).not.toBeNull();
    expect(html.match(/tabindex="0"/g)).toHaveLength(1);
    expect(html.match(/tabindex="-1"/g)).toHaveLength(2);
  });
});
