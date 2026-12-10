import { useSyncExternalStore } from "react";

import type { ChatMeta, TracePayload } from "@/api/types";
import { createEmitter } from "@/utils/emitter";

interface StreamState {
  active: boolean;
  text: string;
  meta: ChatMeta | null;
  trace: TracePayload | null;
}

let state: StreamState = { active: false, text: "", meta: null, trace: null };
let buffer = "";
let flushTimer: number | null = null;
const changes = createEmitter();

function commit(next: StreamState): void {
  state = next;
  changes.emit();
}

function read(): StreamState {
  return state;
}

export function useStream(): StreamState {
  return useSyncExternalStore(changes.subscribe, read);
}

export function getStreamMeta(): ChatMeta | null {
  return state.meta;
}

export function getStreamTrace(): TracePayload | null {
  return state.trace;
}

/** 已收到但可能还没 flush 的全文；停止时按它定稿，不能只取 state.text */
export function getStreamText(): string {
  return buffer;
}

export function startStream(): void {
  buffer = "";
  commit({ active: true, text: "", meta: null, trace: null });
}

export function setStreamMeta(meta: ChatMeta): void {
  commit({ ...state, meta });
}

/** 轨迹是按整份快照推进来的，直接替换 */
export function setStreamTrace(trace: TracePayload): void {
  commit({ ...state, trace });
}

/** token 先累积，40ms 刷一次；避免每个 token 触发订阅者重渲染 */
export function appendToken(token: string): void {
  buffer += token;
  if (flushTimer !== null) return;
  flushTimer = window.setTimeout(() => {
    flushTimer = null;
    commit({ ...state, text: buffer });
  }, 40);
}

export function endStream(finalText?: string): void {
  if (finalText !== undefined) buffer = finalText;
  if (flushTimer !== null) {
    clearTimeout(flushTimer);
    flushTimer = null;
  }
  commit({ active: false, text: buffer, meta: state.meta, trace: state.trace });
}

export function resetStream(): void {
  buffer = "";
  commit({ active: false, text: "", meta: null, trace: null });
}

/** 这一轮转为工具调用：清掉已经显示的文字，轨迹里会保留一份说明 */
export function clearStreamText(): void {
  buffer = "";
  if (flushTimer !== null) {
    clearTimeout(flushTimer);
    flushTimer = null;
  }
  commit({ ...state, text: "" });
}
