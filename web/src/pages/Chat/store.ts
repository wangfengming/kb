import { useSyncExternalStore } from "react";

import { getConversationUsage, getHealth, listMessages, streamChat } from "@/api/client";
import type {
  ChatStep,
  ConversationUsage,
  MessageRow,
  Source,
  StreamEvent,
} from "@/api/types";
import { createEmitter } from "@/utils/emitter";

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
  /** 上下文水位与会话累计用量；新会话在首轮结束前为 null */
  usage: ConversationUsage | null;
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
  usage: null,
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
/** 每轮生成一个序号：被中断或被新轮取代的流，迟到的事件与收尾不得再写状态 */
let runSeq = 0;
/** 会话加载序号：切换会话或新建时递增，迟到的响应直接丢弃 */
let loadSeq = 0;
const changes = createEmitter();

/** 新会话创建时通知一次，载荷是会话 id；界面层负责写地址 */
const created = createEmitter<string>();

export const onConversationCreated = created.subscribe;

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
  if (!message || state.pending || state.isLoadingConversation) return;

  commit({
    messages: [...state.messages, { id: crypto.randomUUID(), role: "user", content: message }],
    pending: true,
    error: null,
  });
  await runStream(message);
}

/** 重新生成：丢掉最后一条回答，用同一个问题再要一次 */
export async function regenerate(): Promise<void> {
  if (state.pending || state.isLoadingConversation) return;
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
  const runId = ++runSeq;
  const local = new AbortController();
  controller = local;
  startStream();

  try {
    await streamChat(
      {
        message,
        conversation_id: state.conversationId,
        doc_ids: null,
        web_mode: state.webMode,
        regenerate: isRegenerate,
      },
      (event) => {
        if (runId === runSeq) handleEvent(event, message);
      },
      local.signal,
    );
  } catch (error) {
    // 已被新轮取代：这一轮的失败不属于当前会话，碰状态会把新回答打断
    if (runId !== runSeq) return;
    if (local.signal.aborted) {
      resetStream();
    } else {
      commit({ error: error instanceof Error ? error.message : "请求失败" });
      endStream();
    }
  } finally {
    if (runId === runSeq) {
      commit({ pending: false });
      controller = null;
    }
  }
}

function handleEvent(event: StreamEvent, message: string): void {
  if (event.type === "session") {
    const isNew = state.conversationId === null;
    commit({ conversationId: event.conversation_id });
    // 侧栏立刻出现这一条，不必等下次刷新
    upsertConversation(event.conversation_id, message);
    if (isNew) {
      created.emit(event.conversation_id);
    }
  } else if (event.type === "meta") {
    setStreamMeta(event.meta);
  } else if (event.type === "trace") {
    setStreamTrace(event.trace);
  } else if (event.type === "retract") {
    clearStreamText();
  } else if (event.type === "token") {
    appendToken(event.text);
  } else if (event.type === "usage") {
    commit({ usage: event.usage });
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
  // 递增两个序号：在途的生成与会话加载都作废，不能把旧内容写进新会话
  runSeq++;
  loadSeq++;
  controller?.abort();
  controller = null;
  resetStream();
  commit({
    conversationId: null,
    messages: [],
    pending: false,
    error: null,
    hasOlder: false,
    isLoadingOlder: false,
    isLoadingConversation: false,
    usage: null,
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
    runSeq++;
    controller?.abort();
    controller = null;
    resetStream();
    commit({ pending: false });
  }
  if (state.conversationId === convId && state.messages.length) return;

  const loadId = ++loadSeq;
  // 加载期间保留上一份消息，避免中间态闪一下空列表
  commit({ isLoadingConversation: true });
  try {
    // 用量是增强信息：读不到也照常打开会话，图标显示空态
    const [page, usage] = await Promise.all([
      listMessages(convId),
      getConversationUsage(convId).catch(() => null),
    ]);
    // 期间又切了会话或点了新对话：这一份属于上一个地址，丢弃
    if (loadId !== loadSeq) return;
    resetStream();
    commit({
      conversationId: convId,
      messages: page.messages.map(toMessage),
      hasOlder: page.has_more,
      error: null,
      isLoadingOlder: false,
      isLoadingConversation: false,
      usage,
    });
  } catch {
    if (loadId !== loadSeq) return;
    // 地址已经指向这个会话：清掉上一份内容，别让发消息落到旧会话里
    commit({
      conversationId: convId,
      messages: [],
      hasOlder: false,
      error: "会话加载失败",
      isLoadingOlder: false,
      isLoadingConversation: false,
      usage: null,
    });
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
    // 期间切了会话：这一页属于上一个会话，不能拼进当前消息
    if (state.conversationId !== conversationId) return;
    commit({
      messages: [...page.messages.map(toMessage), ...state.messages],
      hasOlder: page.has_more,
      isLoadingOlder: false,
    });
  } catch {
    if (state.conversationId !== conversationId) return;
    commit({ isLoadingOlder: false, error: "更早的消息加载失败" });
  }
}

