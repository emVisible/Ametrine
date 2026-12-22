import type { MsgKey } from "../i18n";

export type ConnectionKind =
  | "tailscale"
  | "localhost"
  | "lan"
  | "https"
  | "custom"
  | "none";

export interface ConnectionMode {
  kind: ConnectionKind;
  labelKey: MsgKey;
  hintKey: MsgKey;
  host: string | null;
  baseUrl: string | null;
}

function isTailscaleIpv4(host: string): boolean {
  const match = /^100\.(\d{1,3})\./.exec(host);
  if (!match) return false;
  const second = Number(match[1]);
  return second >= 64 && second <= 127;
}

function isPrivateIpv4(host: string): boolean {
  if (host.startsWith("10.") || host.startsWith("192.168.")) return true;
  const match = /^172\.(\d{1,3})\./.exec(host);
  return !!match && Number(match[1]) >= 16 && Number(match[1]) <= 31;
}

/** 从已配对保存的 baseUrl 推断连接方式；只用于给用户可见提示，不代表链路质量。 */
export function connectionModeFor(
  baseUrl: string | null | undefined,
): ConnectionMode {
  const raw = (baseUrl ?? "").trim();
  let url: URL | null = null;
  if (raw) {
    try {
      url = new URL(raw);
    } catch {
      url = null;
    }
  }
  if (!url) {
    return {
      kind: "none",
      labelKey: "connection.none",
      hintKey: "connection.noneHint",
      host: null,
      baseUrl: null,
    };
  }
  const host = url.hostname.replace(/^\[|\]$/g, "").toLowerCase();
  if (host.endsWith(".ts.net") || isTailscaleIpv4(host)) {
    return {
      kind: "tailscale",
      labelKey: "connection.tailscale",
      hintKey: "connection.tailscaleHint",
      host,
      baseUrl: raw,
    };
  }
  if (host === "localhost" || host === "127.0.0.1" || host === "::1") {
    return {
      kind: "localhost",
      labelKey: "connection.localhost",
      hintKey: "connection.localhostHint",
      host,
      baseUrl: raw,
    };
  }
  if (isPrivateIpv4(host)) {
    return {
      kind: "lan",
      labelKey: "connection.lan",
      hintKey: "connection.lanHint",
      host,
      baseUrl: raw,
    };
  }
  if (url.protocol === "https:") {
    return {
      kind: "https",
      labelKey: "connection.https",
      hintKey: "connection.httpsHint",
      host,
      baseUrl: raw,
    };
  }
  return {
    kind: "custom",
    labelKey: "connection.custom",
    hintKey: "connection.customHint",
    host,
    baseUrl: raw,
  };
}
