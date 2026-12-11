import { useSyncExternalStore } from "react";

import { searchChunks } from "@/api/client";
import type { SearchHit } from "@/api/types";
import { createEmitter } from "@/utils/emitter";

interface SearchState {
  query: string;
  terms: string[];
  hits: SearchHit[];
  summary: string;
  reranked: boolean;
  error: string | null;
  isLoading: boolean;
  hasSearched: boolean;
}

const INITIAL: SearchState = {
  query: "",
  terms: [],
  hits: [],
  summary: "",
  reranked: false,
  error: null,
  isLoading: false,
  hasSearched: false,
};

let state: SearchState = INITIAL;
let requestId = 0;
/** 结果页滚到哪只有返回时才用得上，不参与渲染，不进快照 */
let scrollTop = 0;
const changes = createEmitter();

const read = () => state;

function commit(next: SearchState): void {
  state = next;
  changes.emit();
}

export function useSearch(): SearchState {
  return useSyncExternalStore(changes.subscribe, read);
}

/** 从地址恢复时复用缓存；同词重新提交走 runSearch 强制刷新 */
export function ensureSearch(query: string): void {
  const trimmed = query.trim();
  if (!trimmed) return;
  // 失败结果不当作缓存：重新进入页面时再试一次
  if (state.query === trimmed && (state.isLoading || (state.hasSearched && !state.error))) return;
  void runSearch(trimmed);
}

export async function runSearch(query: string): Promise<void> {
  const trimmed = query.trim();
  if (!trimmed) return;
  const mine = ++requestId;
  scrollTop = 0;
  commit({
    ...state,
    query: trimmed,
    hits: [],
    terms: [],
    summary: "",
    reranked: false,
    error: null,
    isLoading: true,
  });
  try {
    const result = await searchChunks(trimmed);
    if (mine !== requestId) return;
    commit({
      query: result.query,
      terms: result.terms,
      hits: result.hits,
      summary: result.summary,
      reranked: result.reranked,
      error: null,
      isLoading: false,
      hasSearched: true,
    });
  } catch (error) {
    if (mine !== requestId) return;
    commit({
      ...state,
      query: trimmed,
      hits: [],
      terms: [],
      summary: "",
      reranked: false,
      error: error instanceof Error ? error.message : "检索失败",
      isLoading: false,
      hasSearched: true,
    });
  }
}

export function rememberScroll(top: number): void {
  scrollTop = top;
}

export function readScrollTop(): number {
  return scrollTop;
}
