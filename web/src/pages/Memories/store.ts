import { useSyncExternalStore } from "react";

import { createMemory, deleteMemory, listMemories, updateMemory } from "@/api/client";
import type { MemoryKind, MemoryRow } from "@/api/types";
import { createEmitter } from "@/utils/emitter";

import { messageOf, sortMemories } from "./utils";

interface MemoriesState {
  items: MemoryRow[];
  isLoading: boolean;
  error: string | null;
}

let state: MemoriesState = { items: [], isLoading: true, error: null };
/** 列表请求序号：变更后旧列表响应直接丢弃，避免覆盖刚写入的行 */
let listSeq = 0;
const changes = createEmitter();

const read = () => state;

function commit(next: Partial<MemoriesState>): void {
  state = { ...state, ...next };
  changes.emit();
}

export function useMemories(): MemoriesState {
  return useSyncExternalStore(changes.subscribe, read);
}

export async function refreshMemories(): Promise<void> {
  const mine = ++listSeq;
  try {
    const items = await listMemories();
    if (mine !== listSeq) return;
    commit({ items: sortMemories(items), isLoading: false, error: null });
  } catch (error) {
    if (mine !== listSeq) return;
    commit({ isLoading: false, error: messageOf(error) });
  }
}

export async function addMemory(content: string, kind: MemoryKind): Promise<boolean> {
  listSeq += 1;
  try {
    const row = await createMemory({ content, kind });
    commit({ items: sortMemories([row, ...state.items]), error: null });
    return true;
  } catch (error) {
    commit({ error: messageOf(error) });
    return false;
  }
}

export async function saveMemory(id: string, content: string): Promise<boolean> {
  return patch(id, { content });
}

export async function setPinned(id: string, isPinned: boolean): Promise<boolean> {
  return patch(id, { is_pinned: isPinned });
}

/** 改正文或置顶后只替换这一条，避免整页重新拉取 */
async function patch(
  id: string,
  body: { content?: string; is_pinned?: boolean },
): Promise<boolean> {
  listSeq += 1;
  try {
    const row = await updateMemory(id, body);
    commit({
      items: sortMemories(state.items.map((item) => (item.id === id ? row : item))),
      error: null,
    });
    return true;
  } catch (error) {
    commit({ error: messageOf(error) });
    return false;
  }
}

export async function removeMemory(id: string): Promise<void> {
  listSeq += 1;
  try {
    await deleteMemory(id);
    commit({ items: state.items.filter((item) => item.id !== id), error: null });
  } catch (error) {
    commit({ error: messageOf(error) });
  }
}
