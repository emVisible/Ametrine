import type { MsgKey } from "../i18n";

const ACTIVITY_KIND_KEY: Record<string, MsgKey> = {
  chat: "activity.chat",
  retrieval: "activity.retrieval",
  build: "activity.build",
  artifact: "activity.artifact",
  plugin: "activity.plugin",
};

export function activityKindKey(kind: string): MsgKey {
  return ACTIVITY_KIND_KEY[kind] ?? "activity.other";
}
