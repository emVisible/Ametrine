import type { PaAttentionRespond } from "../../api/pa";

/** 把注意力交互转成后端 AttentionRespondIn 接受的最小 payload。 */
export function approvalPayload(outcome: "allowed-once" | "rejected"): PaAttentionRespond {
  return { outcome };
}

export function optionPayload(option: string): PaAttentionRespond {
  return { option };
}

export function answerPayload(answer: string): PaAttentionRespond {
  return { answer };
}
