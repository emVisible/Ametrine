import AsyncStorage from "@react-native-async-storage/async-storage";
import { act, renderHook, waitFor } from "@testing-library/react-native";
import * as Notifications from "expo-notifications";
import { I18nProvider } from "../i18n";
import { usePollingAlerts } from "../push/pollingAlerts";
import { useSession } from "../session/store";

let mockInboxData: unknown = null;
let mockPushState = "off";

jest.mock("../hooks/queries", () => ({
  useInboxQuery: () => ({ data: mockInboxData }),
}));

jest.mock("../push/usePushController", () => ({
  usePushStateValue: () => mockPushState,
}));

function attention(id: string) {
  return {
    id,
    task_id: "t1",
    kind: "question",
    human_action: "需要你回答",
    options: [],
    status: "pending",
  };
}

function inbox(ids: string[]) {
  return {
    attentions: ids.map(attention),
    tasks: [],
    generated_at: `t-${ids.join("-")}`,
  };
}

beforeEach(() => {
  mockInboxData = null;
  mockPushState = "off";
  useSession.setState({
    hydrated: true,
    baseUrl: "https://ametrine.example.com",
    token: "amtm_x",
    device: null,
  });
  (Notifications.getPermissionsAsync as jest.Mock).mockResolvedValue({
    granted: true,
    status: "granted",
    canAskAgain: true,
  });
  (Notifications.scheduleNotificationAsync as jest.Mock).mockClear();
});

it("uses existing attentions as baseline, then notifies for new ones", async () => {
  mockInboxData = inbox(["a1"]);
  const { rerender } = await renderHook(() => usePollingAlerts(), {
    wrapper: I18nProvider,
  });
  expect(Notifications.scheduleNotificationAsync).not.toHaveBeenCalled();

  mockInboxData = inbox(["a1", "a2"]);
  rerender({});
  await waitFor(() =>
    expect(Notifications.scheduleNotificationAsync).toHaveBeenCalledTimes(1),
  );
  const call = (Notifications.scheduleNotificationAsync as jest.Mock).mock
    .calls[0][0];
  expect(call.content.title).toBe("Amy 有 1 项待你处理");
  expect(call.content.body).toBe("");
  expect(call.content.data).toEqual({ attention_id: "a2", url: "/" });
});

it("stays silent when remote push is on or the user opted out", async () => {
  mockPushState = "on";
  mockInboxData = inbox(["a1"]);
  const { rerender } = await renderHook(() => usePollingAlerts(), {
    wrapper: I18nProvider,
  });

  mockInboxData = inbox(["a1", "a2"]);
  rerender({});
  await act(async () => {});
  expect(Notifications.scheduleNotificationAsync).not.toHaveBeenCalled();

  mockPushState = "off";
  await AsyncStorage.setItem("amy.pushDisabled", "1");
  mockInboxData = inbox(["a1", "a2", "a3"]);
  rerender({});
  await act(async () => {});
  expect(Notifications.scheduleNotificationAsync).not.toHaveBeenCalled();
});
