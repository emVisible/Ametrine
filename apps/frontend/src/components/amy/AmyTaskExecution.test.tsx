import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { I18nCtx } from "../../i18n/context";
import { translate } from "../../i18n";
import { TaskExecutionDrawer } from "./AmyTaskExecution";
import { taskDrawerPhase } from "../../utils/amy";

describe("TaskExecutionDrawer", () => {
  it("maps missing/failed task responses to an explicit error phase", () => {
    expect(taskDrawerPhase({ isLoading: true, isError: false, hasTask: false })).toBe("loading");
    expect(taskDrawerPhase({ isLoading: false, isError: true, hasTask: false })).toBe("error");
    expect(taskDrawerPhase({ isLoading: false, isError: true, hasTask: true })).toBe("error");
    expect(taskDrawerPhase({ isLoading: false, isError: false, hasTask: true })).toBe("ready");
    expect(taskDrawerPhase({ isLoading: false, isError: false, hasTask: false })).toBe("empty");
  });

  it("renders header, loading state and a close action from the task id", () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const html = renderToStaticMarkup(
      <QueryClientProvider client={client}>
        <I18nCtx.Provider
          value={{
            lang: "zh-CN",
            setLang: () => {},
            t: (path, vars) => translate("zh-CN", path, vars),
          }}
        >
          <TaskExecutionDrawer taskId="missing-task" sources={[]} onClose={() => {}} />
        </I18nCtx.Provider>
      </QueryClientProvider>,
    );
    expect(html).toContain("执行视图");
    expect(html).toContain("missing-");
    expect(html).toContain("关闭");
  });
});
