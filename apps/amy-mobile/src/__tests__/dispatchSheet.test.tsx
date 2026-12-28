import { cleanup, fireEvent, render, waitFor } from "@testing-library/react-native";
import * as ExpoCrypto from "expo-crypto";
import type {
  MobileDispatchOptions,
  MobileMemoryRecall,
  MobileTaskDetail,
} from "../api/contracts";
import { DispatchSheet } from "../components/DispatchSheet";
import {
  useDispatchOptionsQuery,
  useDispatchTask,
  useMemoryRecallQuery,
} from "../hooks/queries";
import { I18nProvider } from "../i18n";

jest.mock("expo-crypto", () => ({
  randomUUID: jest.fn(() => "req-uuid-0001"),
}));
jest.mock("../hooks/queries", () => ({
  useDispatchOptionsQuery: jest.fn(),
  useDispatchTask: jest.fn(),
  useMemoryRecallQuery: jest.fn(),
}));

const mockOptionsQuery = useDispatchOptionsQuery as jest.Mock;
const mockDispatchTask = useDispatchTask as jest.Mock;
const mockMemoryQuery = useMemoryRecallQuery as jest.Mock;
const randomUUID = ExpoCrypto.randomUUID as jest.Mock;

const options: MobileDispatchOptions = {
  workspaces: [
    { id: "w1", name: "Ametrine" },
    { id: "w2", name: "Docs" },
  ],
  default_workspace_id: "w2",
  presets: [
    {
      preset: "standard",
      version: 1,
      min_artifacts: 0,
      required_evidence: [],
      scan_placeholders: false,
    },
    {
      preset: "report",
      version: 1,
      min_artifacts: 1,
      required_evidence: [],
      scan_placeholders: true,
    },
    {
      preset: "code_change",
      version: 1,
      min_artifacts: 0,
      required_evidence: ["test"],
      scan_placeholders: false,
    },
  ],
  default_preset: "standard",
};

const createdTask = {
  id: "t1",
  title: "写一份对比报告",
  stage: "queued",
  allowed_actions: [],
  latest_report: null,
  pending_attention: null,
  goal: "写一份对比报告",
  acceptance: [],
  attentions: [],
  events: [],
  evidence: [],
  preflight: null,
} as MobileTaskDetail;

let optionsState: {
  data: MobileDispatchOptions | undefined;
  isLoading: boolean;
  isError: boolean;
  error: Error | null;
  refetch: jest.Mock;
};
let taskState: {
  mutate: jest.Mock;
  isPending: boolean;
  isError: boolean;
  error: Error | null;
};
let memoryState: {
  data: MobileMemoryRecall | undefined;
  isFetching: boolean;
  isError: boolean;
  error: Error | null;
};

beforeEach(() => {
  randomUUID.mockReset();
  randomUUID.mockReturnValue("req-uuid-0001");
  optionsState = {
    data: options,
    isLoading: false,
    isError: false,
    error: null,
    refetch: jest.fn(),
  };
  taskState = {
    mutate: jest.fn(),
    isPending: false,
    isError: false,
    error: null,
  };
  memoryState = {
    data: undefined,
    isFetching: false,
    isError: false,
    error: null,
  };
  mockOptionsQuery.mockImplementation(() => optionsState);
  mockDispatchTask.mockImplementation(() => taskState);
  mockMemoryQuery.mockImplementation(() => memoryState);
});

afterEach(async () => {
  await cleanup();
  jest.clearAllMocks();
});

async function renderSheet(handlers?: {
  onClose?: jest.Mock;
  onDispatched?: jest.Mock;
}) {
  const onClose = handlers?.onClose ?? jest.fn();
  const onDispatched = handlers?.onDispatched ?? jest.fn();
  const utils = await render(
    <I18nProvider>
      <DispatchSheet onClose={onClose} onDispatched={onDispatched} />
    </I18nProvider>,
  );
  return { ...utils, onClose, onDispatched };
}

const GOAL_PLACEHOLDER = "例如：调研一下 X，输出一份对比报告";

describe("Amy DispatchSheet", () => {
  it("shows options with default summary and blocks an empty goal", async () => {
    const { getByText, getByTestId, getByLabelText } = await renderSheet();
    expect(getByText("Ametrine")).toBeTruthy();
    expect(getByText("Docs")).toBeTruthy();
    expect(getByText("报告 / 文档")).toBeTruthy();
    expect(getByTestId("dispatch-summary").props.children).toBe(
      "派发到 Docs · 标准 · 标准审批",
    );

    await fireEvent.press(getByLabelText("派发任务"));
    expect(taskState.mutate).not.toHaveBeenCalled();
  });

  it("submits only the mobile whitelist fields with defaults and navigates on success", async () => {
    const onDispatched = jest.fn();
    const { getByPlaceholderText, getByLabelText } = await renderSheet({
      onDispatched,
    });
    await fireEvent.changeText(getByPlaceholderText(GOAL_PLACEHOLDER), "  写一份对比报告 ");
    await fireEvent.press(getByLabelText("派发任务"));

    expect(taskState.mutate).toHaveBeenCalledTimes(1);
    const [body, callbacks] = taskState.mutate.mock.calls[0];
    expect(body).toEqual({
      goal: "写一份对比报告",
      request_id: "req-uuid-0001",
      project_id: "w2",
      acceptance: ["完成用户目标并回报结果", "说明验证方式与产出"],
      deliverable_preset: "standard",
      approval_policy: "standard",
    });
    expect(body).not.toHaveProperty("network");
    expect(body).not.toHaveProperty("context_refs");
    expect(body).not.toHaveProperty("capability_profile");
    expect(body).not.toHaveProperty("budget");
    expect(callbacks.onSuccess).toEqual(expect.any(Function));
    callbacks.onSuccess(createdTask);
    expect(onDispatched).toHaveBeenCalledWith(createdTask);
  });

  it("applies project, preset and advanced strict-approval/title selections", async () => {
    const { getByText, getByTestId, getByPlaceholderText, getByLabelText } =
      await renderSheet();
    await fireEvent.press(getByText("Ametrine"));
    await fireEvent.press(getByText("报告 / 文档"));
    expect(getByTestId("dispatch-summary").props.children).toBe(
      "派发到 Ametrine · 报告 / 文档 · 标准审批",
    );

    await fireEvent.press(getByText("高级选项"));
    await fireEvent.changeText(
      getByPlaceholderText("留空自动取目标首行"),
      " 季度报告 ",
    );
    await fireEvent.press(getByLabelText("审批策略"));
    expect(getByTestId("dispatch-summary").props.children).toBe(
      "派发到 Ametrine · 报告 / 文档 · 严格审批",
    );

    await fireEvent.changeText(getByPlaceholderText(GOAL_PLACEHOLDER), "调研 X");
    await fireEvent.press(getByLabelText("派发任务"));
    const [body] = taskState.mutate.mock.calls[0];
    expect(body).toEqual({
      goal: "调研 X",
      request_id: "req-uuid-0001",
      title: "季度报告",
      project_id: "w1",
      acceptance: ["完成用户目标并回报结果", "说明验证方式与产出"],
      deliverable_preset: "report",
      approval_policy: "strict",
    });
  });

  it("keeps the draft on failure, reuses request_id on retry and rotates after edits", async () => {
    randomUUID
      .mockReset()
      .mockReturnValueOnce("req-first-0001")
      .mockReturnValueOnce("req-second-0002");
    const onClose = jest.fn();
    const onDispatched = jest.fn();
    const utils = await render(
      <I18nProvider>
        <DispatchSheet onClose={onClose} onDispatched={onDispatched} />
      </I18nProvider>,
    );
    const goalInput = utils.getByPlaceholderText(GOAL_PLACEHOLDER);
    await fireEvent.changeText(goalInput, "原始目标");
    await fireEvent.press(utils.getByLabelText("派发任务"));
    expect(taskState.mutate.mock.calls[0][0].request_id).toBe("req-first-0001");

    taskState.isError = true;
    taskState.error = new Error("请求超时");
    await utils.rerender(
      <I18nProvider>
        <DispatchSheet onClose={onClose} onDispatched={onDispatched} />
      </I18nProvider>,
    );
    expect(utils.getByText("派发失败：请求超时")).toBeTruthy();
    expect(
      utils.getByPlaceholderText(GOAL_PLACEHOLDER).props.value,
    ).toBe("原始目标");

    // 未修改草稿直接重试：复用同一 request_id，服务端幂等不会重复建任务。
    await fireEvent.press(utils.getByLabelText("派发任务"));
    expect(taskState.mutate).toHaveBeenCalledTimes(2);
    expect(taskState.mutate.mock.calls[1][0].request_id).toBe("req-first-0001");

    // 用户修改草稿后：下一次提交使用新 request_id。
    await fireEvent.changeText(
      utils.getByPlaceholderText(GOAL_PLACEHOLDER),
      "修改后的目标",
    );
    await fireEvent.press(utils.getByLabelText("派发任务"));
    expect(taskState.mutate).toHaveBeenCalledTimes(3);
    expect(taskState.mutate.mock.calls[2][0].request_id).toBe("req-second-0002");
  });

  it("previews recalled memories, lets the user deselect one and sends only selected ids", async () => {
    memoryState.data = {
      items: [
        { event_id: "ev-000007", excerpt: "回答先给结论再解释" },
        { event_id: "ev-000008", excerpt: "不要用 pnpm" },
      ],
      count: 2,
    };
    const { getByPlaceholderText, getByLabelText, getByText } =
      await renderSheet();
    await fireEvent.changeText(
      getByPlaceholderText(GOAL_PLACEHOLDER),
      "按我的习惯整理这份报告",
    );
    await waitFor(() => expect(getByText("不要用 pnpm")).toBeTruthy());
    expect(getByText("将带入的记忆")).toBeTruthy();
    expect(getByLabelText("回答先给结论再解释").props.accessibilityState).toMatchObject({
      checked: true,
    });
    expect(getByLabelText("不要用 pnpm").props.accessibilityState).toMatchObject({
      checked: true,
    });

    await fireEvent.press(getByLabelText("不要用 pnpm"));
    await waitFor(() =>
      expect(getByLabelText("不要用 pnpm").props.accessibilityState).toMatchObject({
        checked: false,
      }),
    );
    await fireEvent.press(getByLabelText("派发任务"));

    const [body] = taskState.mutate.mock.calls[0];
    expect(body.goal).toBe("按我的习惯整理这份报告");
    expect(body.memory_event_ids).toEqual(["ev-000007"]);
    expect(body).not.toHaveProperty("context_refs");
    expect(body).not.toHaveProperty("network");
  });

  it("keeps dispatch working when memory recall fails", async () => {
    memoryState.isError = true;
    memoryState.error = new Error("后端不可达");
    const { getByPlaceholderText, getByLabelText, getByText } =
      await renderSheet();
    await fireEvent.changeText(
      getByPlaceholderText(GOAL_PLACEHOLDER),
      "按我的习惯整理这份报告",
    );
    await waitFor(() => expect(getByText("记忆召回失败，仍可派发")).toBeTruthy());
    await fireEvent.press(getByLabelText("派发任务"));
    const [body] = taskState.mutate.mock.calls[0];
    expect(body.goal).toBe("按我的习惯整理这份报告");
    expect(body).not.toHaveProperty("memory_event_ids");
  });

  it("disables submission while pending", async () => {
    taskState.isPending = true;
    const { getByLabelText } = await renderSheet();
    const button = getByLabelText("派发中…");
    expect(button).toBeTruthy();
    await fireEvent.press(button);
    expect(taskState.mutate).not.toHaveBeenCalled();
  });

  it("shows options errors with retry and still allows default-preset submission", async () => {
    optionsState.data = undefined;
    optionsState.isError = true;
    optionsState.error = new Error("后端不可达");
    const { getByText, getByPlaceholderText, getByLabelText } =
      await renderSheet();
    expect(getByText("选项读取失败：后端不可达")).toBeTruthy();
    expect(getByText("默认项目")).toBeTruthy();
    await fireEvent.press(getByText("重试"));
    expect(optionsState.refetch).toHaveBeenCalled();

    await fireEvent.changeText(getByPlaceholderText(GOAL_PLACEHOLDER), "默认契约目标");
    await fireEvent.press(getByLabelText("派发任务"));
    expect(taskState.mutate).toHaveBeenCalledWith(
      {
        goal: "默认契约目标",
        request_id: "req-uuid-0001",
        acceptance: ["完成用户目标并回报结果", "说明验证方式与产出"],
        deliverable_preset: "standard",
        approval_policy: "standard",
      },
      expect.any(Object),
    );
  });
});


describe("Amy DispatchSheet target selection", () => {
  it("shows auto target summary and submits existing_session/new_session payloads", async () => {
    optionsState.data = {
      ...options,
      workspaces: [
        { id: "w1", name: "Ametrine" },
        {
          id: "w2",
          name: "Docs",
          primary_session: {
            id: "s-main",
            title: "主会话",
            status: "idle",
          },
          sessions: [
            { id: "s-main", title: "主会话", status: "idle" },
            { id: "s-other", title: "旁支会话", status: "idle" },
          ],
        },
      ],
    };
    const { getByPlaceholderText, getByText, getByTestId, getByLabelText } =
      await renderSheet();
    expect(getByTestId("dispatch-target-summary").props.children).toContain(
      "自动：继续 主会话",
    );
    await fireEvent.changeText(
      getByPlaceholderText(GOAL_PLACEHOLDER),
      "继续主会话工作",
    );
    await fireEvent.press(getByText("继续已有会话"));
    expect(getByTestId("dispatch-target-summary").props.children).toContain(
      "继续会话：主会话",
    );
    await fireEvent.press(getByText("旁支会话"));
    await fireEvent.press(getByLabelText("派发任务"));
    const [existingBody] = taskState.mutate.mock.calls[0];
    expect(existingBody.dispatch_mode).toBe("existing_session");
    expect(existingBody.session_id).toBe("s-other");

    taskState.mutate.mockClear();
    await fireEvent.press(getByText("新建会话"));
    await fireEvent.press(getByLabelText("派发任务"));
    const [newBody] = taskState.mutate.mock.calls[0];
    expect(newBody.dispatch_mode).toBe("new_session");
    expect(newBody).not.toHaveProperty("session_id");
  });
});
