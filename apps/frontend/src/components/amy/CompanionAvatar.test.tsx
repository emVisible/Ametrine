import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { CompanionAvatar } from "./CompanionAvatar";

describe("CompanionAvatar", () => {
  it("uses the original Amy mark for the default companion", () => {
    const html = renderToStaticMarkup(
      <CompanionAvatar
        companion={{ id: "amy", name: "Amy", color: "rose", is_default: true }}
      />,
    );
    expect(html).toContain("<img");
    expect(html).not.toContain(">A<");
  });

  it("uses the companion color and initial for other companions", () => {
    const html = renderToStaticMarkup(
      <CompanionAvatar
        companion={{ id: "lin", name: "Lin", color: "sky", is_default: false }}
      />,
    );
    expect(html).toContain(">L<");
    expect(html).toContain("#0284c7");
    expect(html).not.toContain("<img");
  });
});
