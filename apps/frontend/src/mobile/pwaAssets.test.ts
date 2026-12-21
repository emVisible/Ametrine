import { describe, expect, it } from "vitest";
import manifestRaw from "../../public/manifest.webmanifest?raw";
import swRaw from "../../public/mobile-sw.js?raw";
import indexHtml from "../../index.html?raw";

const iconFiles = Object.keys(import.meta.glob("../../public/icons/*.png"));

describe("PWA assets", () => {
  it("manifest points at /m with required icons and display mode", () => {
    const manifest = JSON.parse(manifestRaw) as {
      start_url: string;
      scope: string;
      display: string;
      icons: { src: string; sizes: string; purpose?: string }[];
    };
    expect(manifest.start_url).toBe("/m");
    expect(manifest.scope).toBe("/m");
    expect(manifest.display).toBe("standalone");
    const purposes = manifest.icons.map((icon) => icon.purpose);
    expect(purposes).toContain("any");
    expect(purposes).toContain("maskable");
    expect(manifest.icons.some((icon) => icon.sizes === "192x192")).toBe(true);
    expect(manifest.icons.some((icon) => icon.sizes === "512x512")).toBe(true);
    for (const icon of manifest.icons) {
      expect(
        iconFiles.some((path) => path.endsWith(`/${icon.src.replace(/^\//, "")}`)),
      ).toBe(true);
    }
    expect(iconFiles.some((path) => path.endsWith("/apple-touch-icon.png"))).toBe(true);
  });

  it("index html links manifest/apple touch and viewport-fit", () => {
    expect(indexHtml).toContain('rel="manifest" href="/manifest.webmanifest"');
    expect(indexHtml).toContain("viewport-fit=cover");
    expect(indexHtml).toContain("apple-touch-icon");
  });

  it("service worker handles push/click without fetch interception or caches", () => {
    expect(swRaw).toContain('addEventListener("push"');
    expect(swRaw).toContain('addEventListener("notificationclick"');
    expect(swRaw).toContain("showNotification");
    expect(swRaw).toContain("openWindow");
    expect(swRaw).not.toContain('addEventListener("fetch"');
    expect(swRaw).not.toContain("caches.");
    expect(swRaw).toContain('body: ""');
  });
});
