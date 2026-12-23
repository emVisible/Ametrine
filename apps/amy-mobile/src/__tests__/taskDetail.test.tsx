import { cleanup, fireEvent, render } from "@testing-library/react-native";
import { Alert } from "react-native";
import TaskDetailScreen from "../../app/task/[id]";
import { I18nProvider } from "../i18n";
import { useSession } from "../session/store";
import {
  useArtifactContentQuery,
  useControlTask,
  useRespondAttention,
  useTaskArtifactsQuery,
  useTaskQuery,
} from "../hooks/queries";

jest.mock("expo-router", () => ({
  useLocalSearchParams: () => ({ id: "t1" }),
  Redirect: () => null,
}));

jest.mock("../hooks/queries", () => ({
  useTaskQuery: jest.fn(),
  useTaskArtifactsQuery: jest.fn(),
  useArtifactContentQuery: jest.fn(),
  useControlTask: jest.fn(),
  useRespondAttention: jest.fn(),
}));

const mockUseTaskQuery = useTaskQuery as jest.Mock;
const mockUseTaskArtifactsQuery = useTaskArtifactsQuery as jest.Mock;
const mockUseArtifactContentQuery = useArtifactContentQuery as jest.Mock;
const mockUseControlTask = useControlTask as jest.Mock;
const mockUseRespondAttention = useRespondAttention as jest.Mock;

const detail = {
  id: "t1",
  title: "移动验证任务",
  stage: "review_ready",
  stage_detail: "review",
  allowed_actions: ["continue", "stop", "steer", "done", "answer"],
  deliverable_preset: "report",
  deliverable_contract: { preset: "report", version: 1 },
  latest_report: { state: "ready", summary: "报告已生成", next_action: null },
  pending_attention: null,
  goal: "验证任务详情与动作",
  acceptance: ["验收通过"],
  attentions: [],
  events: [{ seq: 1, type: "task/created", created_at: "2026-12-21T09:00:00Z" }],
  evidence: [{ id: "e1", kind: "note", summary: "本地验证通过" }],
  preflight: {
    ok: false,
    contract: { preset: "report", version: 1 },
    findings: [
      { code: "missing_artifacts", message: "至少需要 1 个非空产物文件，当前 0 个" },
    ],
    checked_at: "2026-12-21T10:00:00Z",
  },
  created_at: "2026-12-21T09:00:00Z",
  updated_at: "2026-12-21T10:00:00Z",
  ended_at: null,
};

function setupMocks() {
  const mutate = jest.fn();
  mockUseTaskQuery.mockReturnValue({
    data: detail,
    isLoading: false,
    isError: false,
    error: null,
    refetch: jest.fn(),
  });
  mockUseControlTask.mockReturnValue({
    mutate,
    isPending: false,
    isError: false,
    error: null,
  });
  mockUseRespondAttention.mockReturnValue({
    mutate: jest.fn(),
    isPending: false,
    isError: false,
    error: null,
  });
  mockUseTaskArtifactsQuery.mockReturnValue({
    data: { items: [], count: 0 },
    isLoading: false,
    isError: false,
    error: null,
    refetch: jest.fn(),
  });
  mockUseArtifactContentQuery.mockReturnValue({
    data: undefined,
    isLoading: false,
    isError: false,
    error: null,
    refetch: jest.fn(),
  });
  return { mutate };
}

beforeEach(() => {
  mockUseTaskQuery.mockReset();
  mockUseTaskArtifactsQuery.mockReset();
  mockUseArtifactContentQuery.mockReset();
  mockUseControlTask.mockReset();
  mockUseRespondAttention.mockReset();
  useSession.setState({
    hydrated: true,
    baseUrl: "https://ametrine.example.com",
    token: "amtm_test",
    device: null,
  });
});

afterEach(async () => {
  await cleanup();
  jest.restoreAllMocks();
});

async function renderScreen() {
  return render(
    <I18nProvider>
      <TaskDetailScreen />
    </I18nProvider>,
  );
}

describe("Amy TaskDetailScreen", () => {
  it("shows report, preflight findings and only allowed controls", async () => {
    setupMocks();
    const { getByText, queryByText } = await renderScreen();
    expect(getByText("移动验证任务")).toBeTruthy();
    expect(getByText("目标")).toBeTruthy();
    expect(getByText("验证任务详情与动作")).toBeTruthy();
    expect(getByText("报告已生成")).toBeTruthy();
    expect(getByText("交付前检查未通过")).toBeTruthy();
    expect(getByText(/至少需要 1 个非空产物文件，当前 0 个/)).toBeTruthy();
    expect(getByText("忽略检查并完成")).toBeTruthy();
    expect(getByText("继续")).toBeTruthy();
    expect(getByText("停止")).toBeTruthy();
    expect(getByText("发送指示")).toBeTruthy();
    expect(getByText("本地验证通过")).toBeTruthy();
    expect(getByText("task/created")).toBeTruthy();
    // allowed_actions 里的 "answer" 不是任务控制按钮（注意力在卡片里回答）
    expect(queryByText("回答")).toBeNull();
    // preflight 失败时普通完成按钮让位给带原因的忽略流程
    expect(queryByText("完成")).toBeNull();
  });

  it("lists artifacts and opens a text document in the viewer", async () => {
    setupMocks();
    mockUseTaskArtifactsQuery.mockReturnValue({
      data: {
        items: [
          {
            id: "a1",
            title: "交付报告",
            path: "report.md",
            kind: "doc",
            size: 2048,
            previewable: true,
          },
          {
            id: "a2",
            title: "",
            path: "out/blob.bin",
            kind: "file",
            size: 10,
            previewable: false,
          },
        ],
        count: 2,
      },
      isLoading: false,
      isError: false,
      error: null,
      refetch: jest.fn(),
    });
    mockUseArtifactContentQuery.mockReturnValue({
      data: {
        id: "a1",
        title: "交付报告",
        path: "report.md",
        size: 2048,
        binary: false,
        truncated: true,
        content: "# 交付报告\n全部通过",
      },
      isLoading: false,
      isError: false,
      error: null,
      refetch: jest.fn(),
    });
    const { getByText, getAllByText, queryByText } = await renderScreen();
    expect(getByText("文档产物")).toBeTruthy();
    expect(getByText("交付报告")).toBeTruthy();
    expect(getByText("out/blob.bin · 10 B")).toBeTruthy();
    expect(getByText("暂不支持预览")).toBeTruthy();
    expect(queryByText("全部通过", { exact: false })).toBeNull();

    await fireEvent.press(getByText("交付报告"));
    expect(getByText("内容较长，仅显示前面部分。")).toBeTruthy();
    expect(getAllByText(/全部通过/).length).toBeGreaterThan(0);
  });

  it("submits preflight waiver with reason", async () => {
    const { mutate } = setupMocks();
    const { getByPlaceholderText, getByText } = await renderScreen();
    await fireEvent.changeText(
      getByPlaceholderText("忽略原因（必填，将留痕）"),
      " 先交付 ",
    );
    await fireEvent.press(getByText("忽略检查并完成"));
    expect(mutate).toHaveBeenCalledWith(
      {
        taskId: "t1",
        body: { action: "done", meta: { preflight_override_reason: "先交付" } },
      },
      expect.any(Object),
    );
  });

  it("confirms stop via native Alert before submitting", async () => {
    const { mutate } = setupMocks();
    const alertSpy = jest
      .spyOn(Alert, "alert")
      .mockImplementation((_title, _message, buttons) => {
        const confirm = buttons?.find((b) => b.style === "destructive");
        confirm?.onPress?.();
      });
    const { getByText } = await renderScreen();
    await fireEvent.press(getByText("停止"));
    expect(alertSpy).toHaveBeenCalledWith(
      "停止任务？",
      expect.any(String),
      expect.any(Array),
    );
    expect(mutate).toHaveBeenCalledWith(
      { taskId: "t1", body: { action: "stop" } },
      expect.any(Object),
    );
  });

  it("submits steering text", async () => {
    const { mutate } = setupMocks();
    const { getByPlaceholderText, getByText } = await renderScreen();
    await fireEvent.changeText(getByPlaceholderText("输入补充指示…"), "继续做");
    await fireEvent.press(getByText("发送指示"));
    expect(mutate).toHaveBeenCalledWith(
      { taskId: "t1", body: { action: "steer", text: "继续做" } },
      expect.any(Object),
    );
  });

  it("clears steering input after a successful steer", async () => {
    setupMocks();
    const mutate = jest.fn(
      (_vars: unknown, options?: { onSuccess?: () => void }) => {
        options?.onSuccess?.();
      },
    );
    mockUseControlTask.mockReturnValue({
      mutate,
      isPending: false,
      isError: false,
      error: null,
    });
    const { getByPlaceholderText, getByText } = await renderScreen();
    await fireEvent.changeText(getByPlaceholderText("输入补充指示…"), "继续做");
    await fireEvent.press(getByText("发送指示"));
    expect(mutate).toHaveBeenCalled();
    expect(getByPlaceholderText("输入补充指示…").props.value).toBe("");
  });
});
