import { cleanup, fireEvent, render, within } from "@testing-library/react-native";
import TasksScreen from "../../app/(tabs)/tasks";
import { I18nProvider } from "../i18n";
import {
  useDispatchOptionsQuery,
  useDispatchTask,
  useMemoryRecallQuery,
  useProjectsQuery,
  useTasksQuery,
} from "../hooks/queries";

const mockPush = jest.fn();
const mockMutate = jest.fn();
jest.mock("expo-crypto", () => ({
  randomUUID: jest.fn(() => "req-task-screen-0001"),
}));
jest.mock("expo-router", () => ({
  useRouter: () => ({ push: mockPush }),
}));
jest.mock("../hooks/queries", () => ({
  useTasksQuery: jest.fn(),
  useProjectsQuery: jest.fn(),
  useDispatchOptionsQuery: jest.fn(),
  useDispatchTask: jest.fn(),
  useMemoryRecallQuery: jest.fn(),
}));

const mockTasks = useTasksQuery as jest.Mock;
const mockProjects = useProjectsQuery as jest.Mock;
const mockOptions = useDispatchOptionsQuery as jest.Mock;
const mockDispatch = useDispatchTask as jest.Mock;
const mockMemoryRecall = useMemoryRecallQuery as jest.Mock;

beforeEach(() => {
  mockPush.mockReset();
  mockMutate
    .mockReset()
    .mockImplementation(
      (_body, opts?: { onSuccess?: (task: { id: string }) => void }) =>
        opts?.onSuccess?.({ id: "t1" }),
    );
  mockTasks.mockReturnValue({
    data: { items: [], total: 0, has_more: false, limit: 20, offset: 0 },
    isLoading: false,
    isError: false,
    error: null,
    refetch: jest.fn(),
  });
  mockProjects.mockReturnValue({
    data: { items: [], total: 0 },
    isLoading: false,
    isError: false,
    error: null,
    refetch: jest.fn(),
  });
  mockOptions.mockReturnValue({
    data: {
      workspaces: [{ id: "w1", name: "Ametrine" }],
      default_workspace_id: "w1",
      presets: [
        {
          preset: "standard",
          version: 1,
          min_artifacts: 0,
          required_evidence: [],
          scan_placeholders: false,
        },
      ],
      default_preset: "standard",
    },
    isLoading: false,
    isError: false,
    error: null,
    refetch: jest.fn(),
  });
  mockDispatch.mockReturnValue({
    mutate: mockMutate,
    isPending: false,
    isError: false,
    error: null,
  });
  mockMemoryRecall.mockReturnValue({
    data: undefined,
    isFetching: false,
    isError: false,
    error: null,
  });
});

afterEach(async () => {
  await cleanup();
  jest.clearAllMocks();
});

describe("Amy TasksScreen dispatch entry", () => {
  it("opens the dispatch sheet from the tasks header and navigates to the created task", async () => {
    const screen = await render(
      <I18nProvider>
        <TasksScreen />
      </I18nProvider>,
    );
    expect(screen.getByText("还没有任务")).toBeTruthy();

    await fireEvent.press(screen.getByLabelText("派发任务"));
    const sheet = screen.getByTestId("dispatch-sheet");
    const goal = within(sheet).getByPlaceholderText(
      "例如：调研一下 X，输出一份对比报告",
    );
    await fireEvent.changeText(goal, "写一份对比报告");
    await fireEvent.press(within(sheet).getByLabelText("派发任务"));

    expect(mockMutate).toHaveBeenCalledTimes(1);
    expect(mockPush).toHaveBeenCalledWith("/task/t1");
  });
});


describe("Amy TasksScreen projects entry", () => {
  it("renders project cards and navigates to project detail", async () => {
    mockProjects.mockReturnValue({
      data: {
        items: [
          {
            id: "p1",
            name: "Ametrine",
            focus: "修复登录流程",
            confirmed: {
              decisions: 1,
              constraints: 0,
              open_loops: 1,
              next_steps: 1,
            },
            pending_candidates: 0,
            open_loops: [{ log_id: 1, text: "补测试" }],
            next_steps: [{ log_id: 2, text: "跑回归测试" }],
            primary_session: {
              id: "s1",
              title: "持续 repo 会话",
              status: "idle",
            },
            latest_checkpoint: null,
          },
        ],
        total: 1,
      },
      isLoading: false,
      isError: false,
      error: null,
      refetch: jest.fn(),
    });
    const screen = await render(
      <I18nProvider>
        <TasksScreen />
      </I18nProvider>,
    );
    expect(screen.getByText("Ametrine")).toBeTruthy();
    expect(screen.getByText("修复登录流程")).toBeTruthy();
    expect(screen.getByText(/跑回归测试/)).toBeTruthy();
    await fireEvent.press(screen.getByLabelText("查看项目 Ametrine"));
    expect(mockPush).toHaveBeenCalledWith("/project/p1");
  });
});
