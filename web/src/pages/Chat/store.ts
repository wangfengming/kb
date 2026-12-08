import { useSyncExternalStore } from "react";

import { getHealth, listMessages, streamChat } from "@/api/client";
import type { ChatStep, MessageRow, Source, StreamEvent } from "@/api/types";
import { createEmitter } from "@/core/emitter";

import { upsertConversation } from "./conversations";
import {
  appendToken,
  clearStreamText,
  endStream,
  getStreamMeta,
  getStreamTrace,
  resetStream,
  setStreamMeta,
  setStreamTrace,
  startStream,
} from "./stream";

export interface Message {
  id: string;
  role: "user" | "assistant";
  content: string;
  sources?: Source[];
  route?: "kb" | "web" | "chat";
  degraded?: string | null;
  steps?: ChatStep[];
}

export type WebMode = "off" | "auto" | "force";

const WEB_MODE_KEY = "kb.chat.webMode";

interface ChatState {
  conversationId: string | null;
  messages: Message[];
  pending: boolean;
  error: string | null;
  webMode: WebMode;
  isWebSearchAvailable: boolean;
  hasOlder: boolean;
  isLoadingOlder: boolean;
  isLoadingConversation: boolean;
}

let state: ChatState = {
  conversationId: null,
  messages: [],
  pending: false,
  error: null,
  webMode: readStoredWebMode(),
  isWebSearchAvailable: false,
  hasOlder: false,
  isLoadingOlder: false,
  isLoadingConversation: false,
};

/** 读取上次的联网偏好；隐私模式下 localStorage 会抛错，一律退回关闭 */
function readStoredWebMode(): WebMode {
  try {
    // force 已不在界面上暴露，历史值统一收敛成 auto，避免开关显示开却跳过知识库
    const stored = localStorage.getItem(WEB_MODE_KEY);
    if (stored === "auto" || stored === "force") return "auto";
  } catch {
    return "off";
  }
  return "off";
}

function storeWebMode(mode: WebMode): void {
  try {
    localStorage.setItem(WEB_MODE_KEY, mode);
  } catch {
    // 存不了只影响下次进来，不影响本次
  }
}

let controller: AbortController | null = null;
const changes = createEmitter();

/**
 * 新会话创建时只通知一次，由界面层负责写地址。
 * emitter 不带载荷，id 放在 lastCreatedId 里；订阅方读取它，保持只有一种发布订阅件。
 */
const created = createEmitter();
let lastCreatedId: string | null = null;

export function onConversationCreated(listener: (convId: string) => void): () => void {
  return created.subscribe(() => {
    if (lastCreatedId) listener(lastCreatedId);
  });
}

const read = () => state;

function commit(next: Partial<ChatState>): void {
  state = { ...state, ...next };
  changes.emit();
}

export function useChat(): ChatState {
  return useSyncExternalStore(changes.subscribe, read);
}

export async function sendMessage(text: string): Promise<void> {
  const message = text.trim();
  if (!message || state.pending) return;

  commit({
    messages: [...state.messages, { id: crypto.randomUUID(), role: "user", content: message }],
    pending: true,
    error: null,
  });
  await runStream(message);
}

/** 重新生成：丢掉最后一条回答，用同一个问题再要一次 */
export async function regenerate(): Promise<void> {
  if (state.pending) return;
  const lastUser = [...state.messages].reverse().find((item) => item.role === "user");
  if (!lastUser) return;
  const messages = [...state.messages];
  while (messages.length && messages[messages.length - 1].role === "assistant") {
    messages.pop();
  }
  commit({ messages, pending: true, error: null });
  await runStream(lastUser.content, true);
}

async function runStream(message: string, isRegenerate = false): Promise<void> {
  startStream();

  controller = new AbortController();
  try {
    await streamChat(
      {
        message,
        conversation_id: state.conversationId,
        doc_ids: null,
        web_mode: state.webMode,
        regenerate: isRegenerate,
      },
      (event) => handleEvent(event, message),
      controller.signal,
    );
  } catch (error) {
    if (!controller?.signal.aborted) {
      commit({ error: error instanceof Error ? error.message : "请求失败" });
      endStream();
    } else {
      resetStream();
    }
  } finally {
    commit({ pending: false });
    controller = null;
  }
}

function handleEvent(event: StreamEvent, message: string): void {
  if (event.type === "session") {
    const isNew = state.conversationId === null;
    commit({ conversationId: event.conversation_id });
    // 侧栏立刻出现这一条，不必等下次刷新
    upsertConversation(event.conversation_id, message);
    if (isNew) {
      lastCreatedId = event.conversation_id;
      created.emit();
    }
  } else if (event.type === "meta") {
    setStreamMeta(event.meta);
  } else if (event.type === "trace") {
    setStreamTrace(event.trace);
  } else if (event.type === "retract") {
    clearStreamText();
  } else if (event.type === "token") {
    appendToken(event.text);
  } else if (event.type === "done") {
    finishReply(event.content);
  } else if (event.type === "error") {
    commit({ error: event.message });
  }
}

function finishReply(content: string): void {
  const meta = getStreamMeta();
  const trace = getStreamTrace();
  endStream(content);
  commit({
    messages: [
      ...state.messages,
      {
        id: crypto.randomUUID(),
        role: "assistant",
        content,
        sources: meta?.sources ?? [],
        route: meta?.route,
        degraded: meta?.degraded ?? null,
        steps: trace?.steps ?? [],
      },
    ],
  });
}

export function stopStreaming(): void {
  controller?.abort();
}

export function newConversation(): void {
  controller?.abort();
  resetStream();
  commit({
    conversationId: null,
    messages: [],
    pending: false,
    error: null,
    hasOlder: false,
    isLoadingOlder: false,
    isLoadingConversation: false,
  });
}

export function setWebMode(webMode: WebMode): void {
  // force 不在界面上暴露，但保留给接口层使用
  if (webMode !== "off" && !state.isWebSearchAvailable) return;
  commit({ webMode });
  storeWebMode(webMode);
}

/** 服务端没配联网能力时，两个开关保持不可用，避免选了也不生效 */
export async function loadHealth(): Promise<void> {
  try {
    const health = await getHealth();
    commit({
      isWebSearchAvailable: health.web_search_enabled,
      webMode: health.web_search_enabled ? state.webMode : "off",
    });
  } catch {
    commit({ isWebSearchAvailable: false, webMode: "off" });
  }
}

/** 深链或刷新后恢复历史；正在生成时不覆盖当前会话 */
export async function loadConversation(convId: string): Promise<void> {
  if (state.pending) {
    // 切换会话时中断正在生成的回答，避免旧回答留在新会话的界面里
    controller?.abort();
    resetStream();
    commit({ pending: false });
  }
  if (state.conversationId === convId && state.messages.length) return;

  // 加载期间保留上一份消息，避免中间态闪一下空列表
  commit({ isLoadingConversation: true });
  try {
    const page = await listMessages(convId);
    resetStream();
    commit({
      conversationId: convId,
      messages: page.messages.map(toMessage),
      hasOlder: page.has_more,
      error: null,
      isLoadingConversation: false,
    });
  } catch {
    commit({ error: "会话加载失败", isLoadingConversation: false });
  }
}

function toMessage(row: MessageRow): Message {
  return {
    id: String(row.id),
    role: row.role,
    content: row.content,
    route: row.route ?? undefined,
    sources: Array.isArray(row.sources) ? row.sources : [],
    steps: row.trace?.steps ?? [],
  };
}

/** 向上翻页：用当前最早一条的 id 作游标 */
export async function loadOlder(): Promise<void> {
  const { conversationId, messages, hasOlder, isLoadingOlder } = state;
  if (!conversationId || !hasOlder || isLoadingOlder || !messages.length) return;
  const firstId = Number(messages[0].id);
  if (Number.isNaN(firstId)) return;

  commit({ isLoadingOlder: true });
  try {
    const page = await listMessages(conversationId, firstId);
    commit({
      messages: [...page.messages.map(toMessage), ...state.messages],
      hasOlder: page.has_more,
      isLoadingOlder: false,
    });
  } catch {
    commit({ isLoadingOlder: false, error: "更早的消息加载失败" });
  }
}

