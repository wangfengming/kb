import type { ConversationUsage, MessagePage, MessageRow } from "@/api/types";

export const usage: ConversationUsage = {
  context: { used_tokens: 10, compaction_at_tokens: 100, hard_ceiling_tokens: 200, remaining_tokens: 190, ratio: 0.1 },
  cumulative: { input_tokens: 10, output_tokens: 5, cache_hit_tokens: 4, cache_miss_tokens: 6, cache_hit_ratio: 0.4 },
};

export function row(id: number, role: "user" | "assistant", content: string): MessageRow {
  return {
    id,
    role,
    content,
    route: "kb",
    sources: null,
    trace: null,
    created_at: "2026-12-10T10:00:00Z",
    stopped: false,
  };
}

export function page(has_more: boolean, ...messages: MessageRow[]): MessagePage {
  return { messages, has_more };
}
