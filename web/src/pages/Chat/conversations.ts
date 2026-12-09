import { useSyncExternalStore } from "react";

import { deleteConversation, listConversations } from "@/api/client";
import type { ConversationRow } from "@/api/types";
import { createEmitter } from "@/utils/emitter";

interface ConversationsState {
  items: ConversationRow[];
  isLoading: boolean;
  error: string | null;
}

let state: ConversationsState = { items: [], isLoading: false, error: null };
const changes = createEmitter();

const read = () => state;

function commit(next: Partial<ConversationsState>): void {
  state = { ...state, ...next };
  changes.emit();
}

export function useConversations(): ConversationsState {
  return useSyncExternalStore(changes.subscribe, read);
}

export async function refreshConversations(keyword = ""): Promise<void> {
  commit({ isLoading: true });
  try {
    commit({ items: await listConversations(keyword), isLoading: false, error: null });
  } catch {
    commit({ isLoading: false, error: "会话列表加载失败" });
  }
}

/** 首轮提问刚创建会话时先插到本地，免得等下一次刷新才出现 */
export function upsertConversation(id: string, title: string): void {
  if (state.items.some((item) => item.id === id)) return;
  const row: ConversationRow = {
    id,
    title: title.slice(0, 40),
    message_count: 1,
    last_active_at: new Date().toISOString(),
    snippet: null,
  };
  commit({ items: [row, ...state.items] });
}

export function removeConversationLocal(id: string): void {
  commit({ items: state.items.filter((item) => item.id !== id) });
}

/** 搜索走独立请求：不覆盖侧栏列表，也不影响正在浏览的会话 */
export async function searchConversations(keyword: string): Promise<ConversationRow[]> {
  return listConversations(keyword);
}

export async function deleteConversationById(id: string): Promise<void> {
  const previous = state.items;
  removeConversationLocal(id);
  try {
    await deleteConversation(id);
  } catch {
    commit({ items: previous, error: "删除会话失败" });
  }
}

