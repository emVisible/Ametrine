import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import type { BuildEvent } from "../../api/build";
import { translate } from "../../i18n";
import { I18nCtx } from "../../i18n/context";
import { ProcessGroup } from "./ProcessGroup";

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

const events: BuildEvent[] = [
  {
    seq: 1,
    type: "tool/call",
    data: { name: "bash", arguments: "rm -rf build && npm run build" },
    run_id: null,
    created_at: "2026-12-22T00:00:00Z",
  },
  {
    seq: 2,
    type: "tool/result",
    data: { text: "SECRET_RAW_OUTPUT" },
    run_id: null,
    created_at: "2026-12-22T00:00:01Z",
  },
];

describe("Build ProcessGroup", () => {
  it("collapses raw tool process into one readable summary by default", () => {
    const html = wrap(<ProcessGroup events={events} />);
    expect(html).toContain("执行过程");
    expect(html).toContain("1 次工具调用");
    expect(html).toContain("1 条结果");
    expect(html).toContain("最近 bash");
    expect(html).toContain('aria-expanded="false"');
    expect(html).not.toContain("SECRET_RAW_OUTPUT");
    expect(html).not.toContain("rm -rf build");
  });

  it("shows raw parameters and result when opened", () => {
    const html = wrap(<ProcessGroup events={events} defaultOpen />);
    expect(html).toContain("工具调用 · bash");
    expect(html).toContain("rm -rf build");
    expect(html).toContain("SECRET_RAW_OUTPUT");
    expect(html).toContain('aria-expanded="true"');
  });

  it("shows live running/thinking state without a terminal tool yet", () => {
    const html = wrap(
      <ProcessGroup events={[]} running liveReasoning="正在分析需求" />,
    );
    expect(html).toContain("执行中");
    expect(html).toContain("思考中…");
    const opened = wrap(
      <ProcessGroup
        events={[]}
        running
        liveReasoning="正在分析需求"
        defaultOpen
      />,
    );
    expect(opened).toContain("正在分析需求");
  });
});
