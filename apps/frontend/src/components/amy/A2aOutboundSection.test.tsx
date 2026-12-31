import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { I18nCtx } from "../../i18n/context";
import { translate } from "../../i18n";
import { A2aOutboundSection } from "./A2aOutboundSection";

function wrap(client: QueryClient) {
  return renderToStaticMarkup(
    <QueryClientProvider client={client}>
      <I18nCtx.Provider
        value={{
          lang: "zh-CN",
          setLang: () => {},
          t: (path, vars) => translate("zh-CN", path, vars),
        }}
      >
        <A2aOutboundSection />
      </I18nCtx.Provider>
    </QueryClientProvider>,
  );
}

describe("A2aOutboundSection", () => {
  it("renders registered targets, send form and untrusted remote history", () => {
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false, staleTime: Infinity } },
    });
    client.setQueryData(["a2a-outbound-targets"], {
      items: [
        {
          id: "target-1",
          name: "Remote Amy",
          card_url: "https://remote.test/card.json",
          endpoint_url: "https://remote.test/rpc",
          card_sha256: "a".repeat(64),
          status: "active",
          public_request_intake: true,
          skills: [{ id: "public-request-intake" }],
        },
      ],
      total: 1,
    });
    client.setQueryData(["a2a-outbound-requests"], {
      items: [
        {
          id: "req-out-1",
          target_id: "target-1",
          target_name: "Remote Amy",
          client_message_id: "m1",
          text: "请帮我整理公开议程",
          status: "completed",
          remote_task_id: null,
          remote_state: null,
          response_text: "远端回复内容",
          error: "",
          untrusted: true,
        },
      ],
      total: 1,
    });
    const html = wrap(client);
    expect(html).toContain("公网 A2A 出站");
    expect(html).toContain("已登记目标");
    expect(html).toContain("Remote Amy");
    expect(html).toContain("https://remote.test/rpc");
    expect(html).toContain("支持 public-request-intake");
    expect(html).toContain("预览卡片");
    expect(html).toContain("发送消息");
    expect(html).toContain("出站记录");
    expect(html).toContain("外部不可信内容");
    expect(html).toContain("远端回复内容");
  });
});
