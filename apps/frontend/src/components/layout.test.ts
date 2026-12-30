import { describe, expect, it } from "vitest";
import {
  APP_BAR,
  CHAT_COLUMN,
  PAGE_CONTAINER,
  PAGE_PADDING,
  PAGE_STACK,
  PAGE_WIDTHS,
  PANE_SCROLL,
  WORKBENCH_TOP_BAR,
  pageFrame,
} from "./layout";

describe("layout primitives", () => {
  it("builds page frames from one width/padding source", () => {
    expect(PAGE_CONTAINER).toBe(pageFrame("standard"));
    expect(PAGE_CONTAINER).toContain(PAGE_WIDTHS.standard);
    expect(PAGE_CONTAINER).toContain(PAGE_PADDING);
    expect(pageFrame("wide")).toContain(PAGE_WIDTHS.wide);
    expect(pageFrame("reading")).toContain(PAGE_WIDTHS.reading);
    expect(pageFrame("narrow")).toContain(PAGE_WIDTHS.narrow);
    expect(pageFrame("wide")).not.toContain("h-full");
    expect(PAGE_CONTAINER).not.toContain("h-full");
  });

  it("defines one fill-page contract for workbench pages", () => {
    const fill = pageFrame("wide", { fill: true });
    expect(fill).toContain(PAGE_WIDTHS.wide);
    expect(fill).toContain(PAGE_PADDING);
    expect(fill).toContain("h-full min-h-0 flex-col");
    expect(fill).not.toContain("overflow-hidden");
    expect(PANE_SCROLL).toContain("min-h-0 flex-1 overflow-y-auto");
    expect(PAGE_STACK).toBe("flex flex-col gap-4");
  });

  it("exposes shared top bar height and chat column", () => {
    expect(APP_BAR).toBe("h-12");
    expect(WORKBENCH_TOP_BAR).toContain("h-12");
    expect(CHAT_COLUMN).toContain("max-w-[60rem]");
    expect(CHAT_COLUMN).toContain("px-4 md:px-6");
  });
});
