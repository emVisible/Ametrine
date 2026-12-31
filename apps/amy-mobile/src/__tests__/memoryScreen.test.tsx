import { Alert } from "react-native";
import { cleanup, fireEvent, render, waitFor } from "@testing-library/react-native";
import MemoryScreen from "../../app/(tabs)/memory";
import { I18nProvider } from "../i18n";
import {
  useMemoryActions,
  useMemoryCompanionsQuery,
  useMemoryConflictsQuery,
  useMemoryDigestQuery,
  useMemoryItemsQuery,
  useMemoryTimelineQuery,
} from "../hooks/queries";

jest.mock("../hooks/useMemorySync", () => ({
  useMemorySync: jest.fn(),
}));

jest.mock("../hooks/queries", () => ({
  useMemoryCompanionsQuery: jest.fn(),
  useMemoryDigestQuery: jest.fn(),
  useMemoryTimelineQuery: jest.fn(),
  useMemoryItemsQuery: jest.fn(),
  useMemoryConflictsQuery: jest.fn(),
  useMemoryActions: jest.fn(),
}));

const mockCompanions = useMemoryCompanionsQuery as jest.Mock;
const mockDigest = useMemoryDigestQuery as jest.Mock;
const mockTimeline = useMemoryTimelineQuery as jest.Mock;
const mockItems = useMemoryItemsQuery as jest.Mock;
const mockConflicts = useMemoryConflictsQuery as jest.Mock;
const mockActions = useMemoryActions as jest.Mock;

const candidate = {
  id: "cand-1",
  space: "user_core",
  memory_type: "preference",
  status: "candidate",
  summary: "喜欢草莓",
  text: "喜欢草莓",
  created_at: "2026-12-23T10:00:00Z",
};

const active = {
  id: "active-1",
  space: "relationship:amy",
  memory_type: "preference",
  status: "active",
  summary: "喜欢蓝莓",
  text: "用户喜欢蓝莓",
  created_at: "2026-12-22T10:00:00Z",
};

const conflict = {
  id: "conflict-1",
  items: [
    { ...active, id: "conflict-a", text: "住在北京", summary: "住在北京" },
    { ...active, id: "conflict-b", text: "住在上海", summary: "住在上海" },
  ],
};

function mutation() {
  return { mutate: jest.fn(), isPending: false, error: null };
}

let actions: Record<string, ReturnType<typeof mutation>>;

function act(name: string) {
  const entry = actions[name];
  if (!entry) throw new Error(`missing action ${name}`);
  return entry;
}

beforeEach(() => {
  actions = {
    remember: mutation(),
    accept: mutation(),
    reject: mutation(),
    resolve: mutation(),
    feedback: mutation(),
    withhold: mutation(),
    restore: mutation(),
    forget: mutation(),
    erase: mutation(),
  };
  mockActions.mockReturnValue(actions);
  mockCompanions.mockReturnValue({
    data: {
      items: [
        { id: "amy", name: "Amy", space: "relationship:amy", color: "rose" },
        { id: "lin", name: "Lin", space: "relationship:lin", color: "sky" },
      ],
      colors: ["rose", "sky"],
      default_id: "amy",
    },
    refetch: jest.fn(),
  });
  mockDigest.mockImplementation((companion: string) => ({
    data: {
      items: [
        {
          ...active,
          id: `digest-${companion}`,
          summary: `${companion} 的稳定摘要`,
          text: `${companion} 的稳定摘要`,
        },
      ],
      version: "v1",
      chars: 12,
    },
    isLoading: false,
    isError: false,
    error: null,
    refetch: jest.fn(),
  }));
  mockTimeline.mockReturnValue({
    data: {
      items: [
        {
          ...active,
          id: "timeline-1",
          memory_type: "event",
          summary: "一起去看了海",
          text: "一起去看了海",
          observed_at: "2026-12-20T09:00:00Z",
        },
      ],
      total: 1,
    },
    isLoading: false,
    isError: false,
    error: null,
    refetch: jest.fn(),
  });
  mockItems.mockImplementation(
    (params: { status?: string } = {}) => ({
      data: {
        items: params.status === "candidate" ? [candidate] : [active],
        total: 1,
      },
      isLoading: false,
      isError: false,
      error: null,
      refetch: jest.fn(),
    }),
  );
  mockConflicts.mockReturnValue({
    data: { conflicts: [conflict] },
    isLoading: false,
    isError: false,
    error: null,
    refetch: jest.fn(),
  });
});

afterEach(async () => {
  await cleanup();
  jest.restoreAllMocks();
  jest.clearAllMocks();
});

describe("Amy MemoryScreen", () => {
  it("renders companions, digest, timeline, candidates, conflicts and all memories", async () => {
    const screen = await render(
      <I18nProvider>
        <MemoryScreen />
      </I18nProvider>,
    );

    expect(screen.getByText("记忆")).toBeTruthy();
    expect(screen.getByText("关系摘要")).toBeTruthy();
    expect(screen.getByText(/amy 的稳定摘要/)).toBeTruthy();
    expect(screen.getByText("关系时间线")).toBeTruthy();
    expect(screen.getByText("一起去看了海")).toBeTruthy();
    expect(screen.getAllByText("待确认").length).toBeGreaterThanOrEqual(2);
    expect(screen.getByText("冲突待裁决")).toBeTruthy();
    expect(screen.getByText(/住在北京/)).toBeTruthy();
    expect(screen.getByText(/住在上海/)).toBeTruthy();
    expect(screen.getByText("全部记忆")).toBeTruthy();
    expect(screen.getByText("喜欢蓝莓")).toBeTruthy();
    expect(screen.getByText("Lin")).toBeTruthy();
  });

  it("accepts/rejects candidates and resolves conflicts", async () => {
    const screen = await render(
      <I18nProvider>
        <MemoryScreen />
      </I18nProvider>,
    );

    const acceptButtons = screen.getAllByText("收录");
    await fireEvent.press(acceptButtons[0]!);
    expect(act("accept").mutate).toHaveBeenCalledWith("cand-1");

    const rejectButtons = screen.getAllByText("拒绝");
    await fireEvent.press(rejectButtons[0]!);
    expect(act("reject").mutate).toHaveBeenCalledWith("cand-1");

    await fireEvent.press(screen.getByText("保留新"));
    expect(act("resolve").mutate).toHaveBeenCalledWith({
      id: "conflict-1",
      action: "keep_new",
    });
    await fireEvent.press(screen.getByText("都不要"));
    expect(act("resolve").mutate).toHaveBeenCalledWith({
      id: "conflict-1",
      action: "reject_all",
    });
  });

  it("switches companion, filters status, and submits manual remember", async () => {
    const screen = await render(
      <I18nProvider>
        <MemoryScreen />
      </I18nProvider>,
    );

    await fireEvent.press(screen.getByLabelText("Lin"));
    await waitFor(() => {
      expect(mockDigest).toHaveBeenLastCalledWith("lin");
    });
    expect(screen.getByText(/lin 的稳定摘要/)).toBeTruthy();

    await fireEvent.press(screen.getByText("已归档"));
    await waitFor(() => {
      expect(mockItems).toHaveBeenLastCalledWith(
        expect.objectContaining({ status: "archived" }),
      );
    });

    const input = screen.getByPlaceholderText(
      "记一句稳定的偏好、约定或事实…",
    );
    await fireEvent.changeText(input, "  周三晚上一起看电影  ");
    await fireEvent.press(screen.getByText("记住"));
    expect(act("remember").mutate).toHaveBeenCalledWith(
      { text: "周三晚上一起看电影", companion: "lin" },
      expect.objectContaining({ onSuccess: expect.any(Function) }),
    );
  });

  it("runs feedback/withhold/forget/erase actions with destructive confirmation", async () => {
    const alertSpy = jest
      .spyOn(Alert, "alert")
      .mockImplementation((_title, _message, buttons) => {
        const destructive = buttons?.find((b) => b.style === "destructive");
        destructive?.onPress?.();
      });
    const screen = await render(
      <I18nProvider>
        <MemoryScreen />
      </I18nProvider>,
    );

    await fireEvent.press(screen.getByText("有用"));
    expect(act("feedback").mutate).toHaveBeenCalledWith({
      id: "active-1",
      signal: "helpful",
    });
    await fireEvent.press(screen.getByText("记错了"));
    expect(act("feedback").mutate).toHaveBeenCalledWith({
      id: "active-1",
      signal: "wrong",
    });

    const withholds = screen.getAllByText("暂不提及");
    await fireEvent.press(withholds[withholds.length - 1]!);
    expect(act("withhold").mutate).toHaveBeenCalledWith("active-1");

    const forgets = screen.getAllByText("忘记");
    await fireEvent.press(forgets[forgets.length - 1]!);
    expect(alertSpy).toHaveBeenCalled();
    expect(act("forget").mutate).toHaveBeenCalledWith("active-1");
  });

  it("shows erase only for forgotten memories", async () => {
    mockItems.mockImplementation((params: { status?: string } = {}) => ({
      data: {
        items:
          params.status === "candidate"
            ? [candidate]
            : [
                {
                  ...active,
                  id: "forgotten-1",
                  status: "retracted",
                  summary: "已忘记的旧偏好",
                  text: "已忘记的旧偏好",
                },
              ],
        total: 1,
      },
      isLoading: false,
      isError: false,
      error: null,
      refetch: jest.fn(),
    }));
    jest
      .spyOn(Alert, "alert")
      .mockImplementation((_title, _message, buttons) => {
        buttons?.find((b) => b.style === "destructive")?.onPress?.();
      });
    const screen = await render(
      <I18nProvider>
        <MemoryScreen />
      </I18nProvider>,
    );

    await fireEvent.press(screen.getByText("彻底擦除"));
    expect(act("erase").mutate).toHaveBeenCalledWith("forgotten-1");
  });
});
