import { cleanup, fireEvent, render, waitFor } from "@testing-library/react-native";
import ProjectScreen from "../../app/project/[id]";
import type { MobileProjectDetail } from "../api/contracts";
import {
  useProjectCheckpointsQuery,
  useProjectQuery,
  useSendProjectMessage,
} from "../hooks/queries";
import { I18nProvider } from "../i18n";

const mockPush = jest.fn();
jest.mock("expo-router", () => ({
  useLocalSearchParams: () => ({ id: "p1" }),
  useRouter: () => ({ push: mockPush }),
}));
jest.mock("../hooks/queries", () => ({
  useProjectQuery: jest.fn(),
  useProjectCheckpointsQuery: jest.fn(),
  useSendProjectMessage: jest.fn(),
}));

const mockProject = useProjectQuery as jest.Mock;
const mockCheckpoints = useProjectCheckpointsQuery as jest.Mock;
const mockSend = useSendProjectMessage as jest.Mock;

const detail: MobileProjectDetail = {
  project: { id: "p1", name: "Ametrine" },
  primary_session: { id: "s1", title: "主会话", status: "idle" },
  state: {
    revision: 3,
    updated_at: null,
    focus: "修复登录流程",
    brief: "主会话持续工作中",
    decisions: [{ log_id: 1, text: "使用 cookie 会话" }],
    constraints: [],
    open_loops: [{ log_id: 2, text: "补充过期会话测试" }],
    next_steps: [{ log_id: 3, text: "跑一轮回归测试" }],
    notes: [],
  },
  candidates: [],
  sessions: [
    {
      id: "s1",
      title: "主会话",
      status: "idle",
      latest_checkpoint: {
        log_id: 9,
        summary: "完成登录修复并跑通测试",
        changed_files: ["login.py"],
      },
    },
  ],
  tasks: [
    {
      id: "t1",
      title: "修复登录",
      stage: "working",
      latest_report: { state: "progress", summary: "已跑通测试" },
    },
  ],
  reviews: [{ id: 7, summary: "项目回顾：已确认决策 1 条" }],
  sync: {
    pending_jobs: 1,
    running_jobs: 0,
    latest_checkpoint_id: 9,
    last_synced_at: "2026-12-28T00:35:00Z",
  },
};

let sendState: { mutate: jest.Mock; isPending: boolean; isError: boolean; error: Error | null };

beforeEach(() => {
  mockPush.mockReset();
  sendState = {
    mutate: jest.fn((_body, opts?: { onSuccess?: () => void }) => opts?.onSuccess?.()),
    isPending: false,
    isError: false,
    error: null,
  };
  mockProject.mockReturnValue({
    data: detail,
    isLoading: false,
    isError: false,
    error: null,
    refetch: jest.fn(),
  });
  mockCheckpoints.mockReturnValue({
    data: {
      items: [
        {
          id: 9,
          session_id: "s1",
          summary: "完成登录修复并跑通测试",
          changed_files: ["login.py"],
        },
      ],
      has_more: false,
      limit: 20,
      offset: 0,
    },
    isLoading: false,
    isError: false,
    error: null,
    refetch: jest.fn(),
  });
  mockSend.mockImplementation(() => sendState);
});

afterEach(async () => {
  await cleanup();
  jest.clearAllMocks();
});

describe("Amy ProjectScreen", () => {
  it("renders project state, sessions, checkpoints, tasks and reviews", async () => {
    const screen = await render(
      <I18nProvider>
        <ProjectScreen />
      </I18nProvider>,
    );
    expect(screen.getByText("Ametrine")).toBeTruthy();
    expect(screen.getByText("修复登录流程")).toBeTruthy();
    expect(screen.getByText("使用 cookie 会话")).toBeTruthy();
    expect(screen.getByText("补充过期会话测试")).toBeTruthy();
    expect(screen.getByText("跑一轮回归测试")).toBeTruthy();
    expect(screen.getAllByText("完成登录修复并跑通测试").length).toBeGreaterThan(0);
    expect(screen.getAllByText("主会话").length).toBeGreaterThan(0);
    expect(screen.getByText("修复登录")).toBeTruthy();
    expect(screen.getByText("项目回顾：已确认决策 1 条")).toBeTruthy();
    expect(screen.getByText(/待同步 1/)).toBeTruthy();
  });

  it("sends a message to the main session and shows success", async () => {
    const screen = await render(
      <I18nProvider>
        <ProjectScreen />
      </I18nProvider>,
    );
    const input = screen.getByLabelText("给主会话发一条消息…");
    await fireEvent.changeText(input, "继续检查登录流程");
    await fireEvent.press(screen.getByLabelText("发送"));
    await waitFor(() => expect(sendState.mutate).toHaveBeenCalledTimes(1));
    expect(sendState.mutate.mock.calls[0][0]).toEqual({ text: "继续检查登录流程" });
    expect(screen.getByText("已发送到主会话")).toBeTruthy();
  });

  it("shows error state when the project fails to load", async () => {
    mockProject.mockReturnValue({
      data: undefined,
      isLoading: false,
      isError: true,
      error: new Error("not found"),
      refetch: jest.fn(),
    });
    const screen = await render(
      <I18nProvider>
        <ProjectScreen />
      </I18nProvider>,
    );
    expect(screen.getByText(/项目加载失败/)).toBeTruthy();
  });
});
