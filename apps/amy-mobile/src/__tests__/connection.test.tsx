import { cleanup, render } from "@testing-library/react-native";
import { ConnectionBadge } from "../components/ConnectionBadge";
import { connectionModeFor } from "../helpers/connection";
import { I18nProvider } from "../i18n";

afterEach(cleanup);

describe("connection mode helper", () => {
  it("classifies tailscale, localhost, lan, https proxy and fallback addresses", () => {
    expect(
      connectionModeFor("https://thawns-mac-mini.tail4dc69a.ts.net"),
    ).toMatchObject({
      kind: "tailscale",
      labelKey: "connection.tailscale",
      host: "thawns-mac-mini.tail4dc69a.ts.net",
    });
    expect(connectionModeFor("https://100.105.250.33")).toMatchObject({
      kind: "tailscale",
    });
    expect(connectionModeFor("http://localhost:3000")).toMatchObject({
      kind: "localhost",
    });
    expect(connectionModeFor("http://127.0.0.1:3000")).toMatchObject({
      kind: "localhost",
    });
    expect(connectionModeFor("http://192.168.1.5:3000")).toMatchObject({
      kind: "lan",
    });
    expect(connectionModeFor("http://172.16.30.101:3000")).toMatchObject({
      kind: "lan",
    });
    expect(connectionModeFor("http://10.0.0.8:3000")).toMatchObject({
      kind: "lan",
    });
    expect(connectionModeFor("https://ametrine.example.com")).toMatchObject({
      kind: "https",
    });
    expect(connectionModeFor("http://example.com")).toMatchObject({
      kind: "custom",
    });
    expect(connectionModeFor(null)).toMatchObject({ kind: "none" });
    expect(connectionModeFor("not a url")).toMatchObject({ kind: "none" });
  });
});

describe("ConnectionBadge", () => {
  it("shows a Tailscale pill with an explanatory accessibility label", async () => {
    const screen = await render(
      <I18nProvider>
        <ConnectionBadge baseUrl="https://thawns-mac-mini.tail4dc69a.ts.net" />
      </I18nProvider>,
    );
    expect(screen.getByText("Tailscale 私有连接")).toBeTruthy();
    const badge = screen.getByTestId("connection-badge");
    expect(badge.props.accessibilityLabel).toContain("连接方式");
    expect(badge.props.accessibilityLabel).toContain("Tailscale 私有连接");
    expect(badge.props.accessibilityLabel).toContain("保持手机 Tailscale 开启");
  });

  it("shows local-forward and no badge without a base url", async () => {
    const local = await render(
      <I18nProvider>
        <ConnectionBadge baseUrl="http://localhost:3000" showHost />
      </I18nProvider>,
    );
    expect(local.getByText("本机转发（USB）")).toBeTruthy();
    expect(local.getByText("localhost")).toBeTruthy();
    expect(
      local.getByTestId("connection-badge").props.accessibilityLabel,
    ).toContain("拔线或转发失效会断开");

    await cleanup();
    const none = await render(
      <I18nProvider>
        <ConnectionBadge baseUrl={null} />
      </I18nProvider>,
    );
    expect(none.queryByTestId("connection-badge")).toBeNull();
  });
});
