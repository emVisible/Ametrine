import { cleanup, fireEvent, render } from "@testing-library/react-native";
import { AttentionCard } from "../components/AttentionCard";
import { I18nProvider } from "../i18n";

async function renderWithI18n(node: React.ReactNode) {
  return render(<I18nProvider>{node}</I18nProvider>);
}

afterEach(async () => {
  await cleanup();
});

describe("Amy AttentionCard", () => {
  it("submits approval decisions", async () => {
    const onRespond = jest.fn();
    const { getByText } = await renderWithI18n(
      <AttentionCard
        attention={{
          id: "a1",
          task_id: "t1",
          kind: "approval",
          human_action: "批准执行命令",
          options: [],
          status: "pending",
          task_title: "修复登录",
        }}
        onRespond={onRespond}
      />,
    );
    await fireEvent.press(getByText("允许一次"));
    expect(onRespond).toHaveBeenCalledWith({ outcome: "allowed-once" });
    await fireEvent.press(getByText("拒绝"));
    expect(onRespond).toHaveBeenCalledWith({ outcome: "rejected" });
  });

  it("renders question options and submits text answers", async () => {
    const onRespond = jest.fn();
    const { getByText, getByPlaceholderText } = await renderWithI18n(
      <AttentionCard
        attention={{
          id: "a2",
          task_id: "t1",
          kind: "question",
          human_action: "选择发布方案",
          options: [{ value: "canary", label: "灰度发布" }],
          status: "pending",
        }}
        onRespond={onRespond}
      />,
    );
    await fireEvent.press(getByText("灰度发布"));
    expect(onRespond).toHaveBeenCalledWith({ option: "canary" });
    await fireEvent.changeText(getByPlaceholderText("输入回答…"), " 方案 A ");
    await fireEvent.press(getByText("回答"));
    expect(onRespond).toHaveBeenCalledWith({ answer: "方案 A" });
  });
});
