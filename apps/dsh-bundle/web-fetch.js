/**
 * Ametrine Build 的 web 抓取 provider（out-of-tree，不修改 dsh 安装目录）。
 *
 * 复用 @deepseek-ai/dsh-web-fetch-http 的 HttpFetchProvider 传输/限额/解码实现，
 * 只覆盖 followAndRead：对跨源重定向按 Location 逐跳跟随（仍受外层层代理的
 * allowlist/full 与 SSRF 审计约束），并拒绝直接访问本机/私网/元数据地址与凭据 URL。
 */
import { isIP } from "node:net";

export const name = "ametrine-web-fetch";
export const inject = ["web"];

const PROVIDER_ID = "ametrine-http";
const MAX_URL_LENGTH = 2048;
const MAX_REDIRECTS = 8;
const LIMITS = {
  maxResponseBytes: 5_000_000,
  maxBodyChars: 100_000,
  timeoutMs: 30_000,
  maxRedirects: MAX_REDIRECTS,
  userAgent: "deepseek-harness/0.0.1 (+https://github.com/deepseek-ai)",
};
const REDIRECT_STATUSES = new Set([301, 302, 303, 307, 308]);
const BLOCKED_HOSTNAMES = new Set([
  "localhost",
  "metadata",
  "metadata.google.internal",
  "instance-data",
  "169.254.169.254",
]);

/** 本机/私网/保留地址与内部主机名；域名交给出口代理在解析后拦截私网地址。 */
export function isBlockedHost(rawHost) {
  const host = String(rawHost || "")
    .trim()
    .toLowerCase()
    .replace(/^\[|\]$/g, "")
    .replace(/\.$/, "");
  if (!host) return true;
  if (
    BLOCKED_HOSTNAMES.has(host) ||
    host.endsWith(".localhost") ||
    host.endsWith(".internal") ||
    host.endsWith(".local")
  ) {
    return true;
  }
  const kind = isIP(host);
  if (kind === 4) {
    const parts = host.split(".").map(Number);
    const [a, b, c] = parts;
    if (a === 0 || a === 10 || a === 127) return true;
    if (a === 100 && b >= 64 && b <= 127) return true;
    if (a === 169 && b === 254) return true;
    if (a === 172 && b >= 16 && b <= 31) return true;
    if (a === 192 && b === 168) return true;
    if (a === 192 && b === 0 && (c === 0 || c === 2)) return true;
    if (a === 198 && (b === 18 || b === 19)) return true;
    if (a === 198 && b === 51 && c === 100) return true;
    if (a === 203 && b === 0 && c === 113) return true;
    if (a >= 224) return true;
    return false;
  }
  if (kind === 6) {
    // 只放行公网单播 2000::/3；拒绝 ::、::1、fc00::/7、fe80::/10、ff00::/8 与 v4-mapped。
    const first = parseInt(host.split(":")[0] || "0", 16);
    if (Number.isNaN(first)) return true;
    return (first & 0xe000) !== 0x2000;
  }
  return false;
}

function runtimeEntry() {
  const raw = process.env.AMETRINE_DSH_ENTRY || process.argv[1];
  if (!raw) throw new Error("ametrine web-fetch: cannot locate dsh runtime entry");
  return raw;
}

let providerPromise;

async function loadProvider() {
  const [{ createRequire }, { realpathSync }, { pathToFileURL }] = await Promise.all([
    import("node:module"),
    import("node:fs"),
    import("node:url"),
  ]);
  const requireFromRuntime = createRequire(realpathSync(runtimeEntry()));
  const [fetchPkgUrl, webPkgUrl] = [
    pathToFileURL(requireFromRuntime.resolve("@deepseek-ai/dsh-web-fetch-http")).href,
    pathToFileURL(requireFromRuntime.resolve("@deepseek-ai/dsh-web")).href,
  ];
  const [{ HttpFetchProvider }, { WebError }] = await Promise.all([
    import(fetchPkgUrl),
    import(webPkgUrl),
  ]);

  const validateUrl = (input) => {
    if (typeof input !== "string" || input.length > MAX_URL_LENGTH) {
      throw new WebError(
        `URL exceeds the maximum length of ${MAX_URL_LENGTH}`,
        "WEB_INVALID_URL",
      );
    }
    let url;
    try {
      url = new URL(input);
    } catch (error) {
      throw new WebError(`invalid URL: ${input}`, "WEB_INVALID_URL", { cause: error });
    }
    if (url.protocol !== "http:" && url.protocol !== "https:") {
      throw new WebError(
        `unsupported URL scheme "${url.protocol}" (only http and https are allowed)`,
        "WEB_INVALID_URL",
      );
    }
    if (url.username.length > 0 || url.password.length > 0) {
      throw new WebError("credentials in URLs are not allowed", "WEB_BLOCKED_URL");
    }
    if (isBlockedHost(url.hostname)) {
      throw new WebError(
        `destination address is not allowed: ${url.hostname}`,
        "WEB_BLOCKED_URL",
      );
    }
    return url;
  };

  class AmetrineHttpFetchProvider extends HttpFetchProvider {
    async followAndRead(initialUrl, signal) {
      let currentUrl = validateUrl(initialUrl);
      const seen = new Set([currentUrl.href]);
      let redirectsFollowed = 0;
      for (;;) {
        const response = await this.requestOnce(currentUrl, signal);
        if (REDIRECT_STATUSES.has(response.status)) {
          const cancel = () => response.body?.cancel().catch(() => {});
          if (redirectsFollowed >= MAX_REDIRECTS) {
            await cancel();
            throw new WebError(
              `exceeded the maximum of ${MAX_REDIRECTS} redirects`,
              "WEB_REDIRECT_BLOCKED",
            );
          }
          const location = response.headers.get("location");
          if (location === null) {
            await cancel();
            throw new WebError(
              `redirect response (HTTP ${response.status}) without a Location header`,
              "WEB_PROVIDER_ERROR",
            );
          }
          let target;
          try {
            target = new URL(location, currentUrl);
          } catch (error) {
            await cancel();
            throw new WebError(
              `invalid redirect Location "${location}"`,
              "WEB_PROVIDER_ERROR",
              { cause: error },
            );
          }
          let nextUrl;
          try {
            nextUrl = validateUrl(target.href);
          } catch (error) {
            await cancel();
            throw error;
          }
          await cancel();
          if (seen.has(nextUrl.href)) {
            throw new WebError(
              `redirect loop detected at ${nextUrl.href}`,
              "WEB_REDIRECT_BLOCKED",
            );
          }
          seen.add(nextUrl.href);
          redirectsFollowed++;
          currentUrl = nextUrl;
          continue;
        }
        return await this.readBody(response, currentUrl, signal);
      }
    }
  }

  const provider = new AmetrineHttpFetchProvider(LIMITS);
  provider.id = PROVIDER_ID;
  provider.title = "Ametrine HTTP";
  provider.description = {
    en: "Public HTTP(S) fetch through the session proxy; follows cross-origin redirects with per-hop safety checks and limits.",
    zh: "经会话代理访问公网 HTTP(S)，按跳校验并跟随跨源重定向，保持大小/字符/超时上限。",
  };
  return provider;
}

function getProvider() {
  if (!providerPromise) providerPromise = loadProvider();
  return providerPromise;
}

export function apply(ctx) {
  const provider = {
    id: PROVIDER_ID,
    title: "Ametrine HTTP",
    description: {
      en: "Public HTTP(S) fetch through the session proxy; follows cross-origin redirects with per-hop safety checks and limits.",
      zh: "经会话代理访问公网 HTTP(S)，按跳校验并跟随跨源重定向，保持大小/字符/超时上限。",
    },
    available() {
      return true;
    },
    async fetch(request, signal) {
      const inner = await getProvider();
      return await inner.fetch(request, signal);
    },
  };
  ctx.effect(() => {
    const dispose = ctx.web.registerFetchProvider(provider);
    return dispose;
  }, "ametrine-web-fetch.register");
}
