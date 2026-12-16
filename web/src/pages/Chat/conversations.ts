import { useSyncExternalStore } from "react";

import { deleteConversation, listConversations, renameConversation } from "@/api/client";
import type { ConversationRow, SearchScope } from "@/api/types";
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

/** 首轮提问刚创建会话时先插到本地，免得等下一次刷新才出现；标题等起名回来再填 */
export function upsertConversation(id: string): void {
  if (state.items.some((item) => item.id === id)) return;
  const row: ConversationRow = {
    id,
    title: "新会话",
    message_count: 1,
    last_active_at: new Date().toISOString(),
  };
  commit({ items: [row, ...state.items] });
}

/** 起名回来后只改标题：顺序、计数与最近活动时间都不动 */
export function applyTitle(id: string, title: string): void {
  const index = state.items.findIndex((item) => item.id === id);
  if (index < 0 || state.items[index].title === title) return;
  const items = [...state.items];
  items[index] = { ...items[index], title };
  commit({ items });
}

export function removeConversationLocal(id: string): void {
  commit({ items: state.items.filter((item) => item.id !== id) });
}

/** 搜索走独立请求：不覆盖侧栏列表，也不影响正在浏览的会话 */
export async function searchConversations(keyword: string, scope: SearchScope = "title"): Promise<ConversationRow[]> {
  return listConversations(keyword, scope);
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

/** 改标题：先乐观更新侧栏与页头，失败回滚并提示 */
export async function renameConversationById(id: string, title: string): Promise<boolean> {
  const trimmed = title.trim().slice(0, 80);
  if (!trimmed) return false;
  const previous = state.items;
  commit({
    items: state.items.map((item) => (item.id === id ? { ...item, title: trimmed } : item)),
  });
  try {
    await renameConversation(id, trimmed);
    return true;
  } catch {
    // 失败由弹窗自己提示：侧栏的错误行会一直留着，直到下一次刷新才清掉
    commit({ items: previous });
    return false;
  }
}
