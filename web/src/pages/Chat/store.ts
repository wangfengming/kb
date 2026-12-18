import { useSyncExternalStore } from "react";

import { getConversationUsage, getHealth, listMessages, streamChat } from "@/api/client";
import type { StreamEvent } from "@/api/types";
import { createEmitter } from "@/utils/emitter";

import { applyTitle, upsertConversation } from "./conversations";
import { createContinuation } from "./continuation";
import {
  appendToken,
  clearStreamText,
  endStream,
  getStreamMeta,
  getStreamText,
  getStreamTrace,
  resetStream,
  setStreamMeta,
  setStreamTrace,
  startStream,
} from "./stream";
import type { ChatState, Message, WebMode } from "./types";
import { isPersistedId, lastUserIndex, toAssistantMessage, toMessage } from "./utils";
import { readStoredWebMode, storeWebMode } from "./webMode";

export type { ChatState, Message, WebMode };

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
  editingId: null,
  continuingId: null,
};

let controller: AbortController | null = null;
/** 每轮生成一个序号：被中断或被新轮取代的流，迟到的事件与收尾不得再写状态 */
let runSeq = 0;
/** 本轮已收到 done：之后再中止不能补写回答，也不该掐掉补推标题的连接 */
let replySettled = false;
/** 会话加载序号：切换会话或新建时递增，迟到的响应直接丢弃 */
let loadSeq = 0;
const changes = createEmitter();

/** 新会话创建时通知一次，载荷是会话 id；界面层负责写地址 */
const created = createEmitter<string>();

export const onConversationCreated = created.subscribe;

const read = () => state;

const continuation = createContinuation({
  read,
  commit,
  runStream,
  endStream,
  getStreamText,
  getStreamTrace,
});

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
    messages: [
      ...state.messages,
      {
        id: crypto.randomUUID(),
        role: "user",
        content: message,
        createdAt: new Date().toISOString(),
      },
    ],
    pending: true,
    error: null,
    editingId: null,
  });
  await runStream(message);
}

/** 重试末轮时，只有已落库的提问能使用服务端的重新生成路径。 */
export async function regenerate(): Promise<void> {
  if (state.pending || state.isLoadingConversation) return;
  const index = lastUserIndex(state.messages);
  if (index < 0) return;
  const lastUser = state.messages[index];
  const messages = state.messages.slice(0, index + 1);
  const previousAnswers = state.messages.slice(index + 1);
  commit({ messages, pending: true, error: null, editingId: null });
  await runStream(lastUser.content, { regenerate: isPersistedId(lastUser.id), previousAnswers });
}

/** 继续生成：沿用被停止那条回答的半截内容续写，不重新检索、不从头再来 */
export function continueAnswer(messageId: string): Promise<void> {
  return continuation.start(messageId);
}

/** 进入编辑态：只允许改最后一条提问，气泡位置换成输入框 */
export function startEdit(messageId: string): void {
  if (state.pending || state.isLoadingConversation) return;
  const index = lastUserIndex(state.messages);
  const target = index >= 0 ? state.messages[index] : null;
  if (!target || target.id !== messageId) return;
  commit({ editingId: target.id, error: null });
}

export function cancelEdit(): void {
  if (state.editingId === null) return;
  commit({ editingId: null });
}

/** 已保存的旧轮次保留到服务端确认替换，准备阶段失败时仍可继续编辑。 */
export async function sendEdited(text: string): Promise<void> {
  const editingId = state.editingId;
  if (!editingId || state.pending || state.isLoadingConversation) return;
  const message = text.trim();
  if (!message) return;
  const index = state.messages.findIndex((item) => item.id === editingId);
  if (index < 0) {
    commit({ editingId: null });
    return;
  }
  // 乐观插入、还没拿到库 id 的提问没有服务端记录，按普通提问重发即可
  const editMessageId = isPersistedId(editingId) ? editingId : undefined;
  if (!editMessageId) adoptUserMessageId(editingId, message);
  commit({ editingId: null, pending: true, error: null });
  await runStream(message, { editMessageId });
}

interface StreamOptions {
  regenerate?: boolean;
  previousAnswers?: Message[];
  /** 编辑重发：被改写的提问 id（库里的数字 id） */
  editMessageId?: string;
  /** 续写：目标回答 id（库里的数字 id） */
  continueMessageId?: string;
}

async function runStream(message: string, options: StreamOptions = {}): Promise<void> {
  const runId = ++runSeq;
  replySettled = false;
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
        regenerate: options.regenerate ?? false,
        edit_message_id: options.editMessageId ? Number(options.editMessageId) : undefined,
        continue_message_id: options.continueMessageId ? Number(options.continueMessageId) : undefined,
      },
      (event) => {
        if (runId !== runSeq) return;
        if (event.type === "user") {
          adoptUserMessageId(String(event.message_id), options.editMessageId ? message : undefined);
        } else {
          handleEvent(event, options.previousAnswers);
        }
      },
      local.signal,
    );
  } catch (error) {
    // 已被新轮取代：这一轮的失败不属于当前会话，碰状态会把新回答打断
    if (runId !== runSeq) return;
    if (local.signal.aborted) {
      // 用户主动停止：已经收到的内容定稿成一条「已停止」回答，服务端同时也会落库。
      // done 之后才停的不算：回答已经定稿，再走一次会重复写一条
      if (!replySettled) {
        if (state.continuingId) continuation.finishStopped();
        else finishStopped();
      }
    } else {
      finishError(error instanceof Error ? error.message : "请求失败", options.previousAnswers);
    }
  } finally {
    if (runId === runSeq) {
      commit({ pending: false });
      controller = null;
    }
  }
}

function handleEvent(event: Exclude<StreamEvent, { type: "user" }>, previousAnswers?: Message[]): void {
  if (event.type === "session") {
    const isNew = state.conversationId === null;
    commit({ conversationId: event.conversation_id });
    // 侧栏立刻出现这一条（标题等起名回来再填），不必等下次刷新
    upsertConversation(event.conversation_id);
    if (isNew) {
      created.emit(event.conversation_id);
    }
  } else if (event.type === "title") {
    applyTitle(event.conversation_id, event.title);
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
    replySettled = true;
    if (state.continuingId) continuation.finish(event.content);
    else finishReply(event.content);
  } else if (event.type === "error") {
    finishError(event.message, previousAnswers);
  }
}

/** 编辑确认时一并切换正文与 ID，避免压缩失败覆盖仍有效的旧问答。 */
function adoptUserMessageId(messageId: string, content?: string): void {
  const index = lastUserIndex(state.messages);
  if (index < 0) return;
  const previous = state.messages[index];
  const messages = content === undefined ? [...state.messages] : state.messages.slice(0, index + 1);
  messages[index] =
    content === undefined
      ? { ...previous, id: messageId }
      : { ...previous, id: messageId, content, createdAt: new Date().toISOString() };
  commit({ messages });
}

function finishError(error: string, previousAnswers?: Message[]): void {
  if (state.continuingId) resetStream();
  else endStream();
  // 重新生成只有成功时才替换库里的回答，错误收尾应继续展示原回答。
  const restore = previousAnswers?.length && !replySettled && state.messages.at(-1)?.role === "user";
  const messages = restore ? [...state.messages, ...previousAnswers] : state.messages;
  commit({ messages, continuingId: null, error });
}

function finishReply(content: string): void {
  endStream(content);
  commit({
    messages: [...state.messages, toAssistantMessage(content, getStreamMeta(), getStreamTrace())],
  });
}

/** 停止生成：一个字都没收到就不留空回答，提问会被保留，可以重试或编辑 */
function finishStopped(): void {
  const text = getStreamText();
  endStream(text);
  if (!text.trim()) return;
  commit({
    messages: [...state.messages, toAssistantMessage(text, getStreamMeta(), getStreamTrace(), true)],
  });
}

export function stopStreaming(): void {
  if (continuation.cancelLookup()) return;
  // done 之后停止按钮已经没有意义；别 abort，否则补推标题的连接也一起断掉
  if (replySettled) return;
  controller?.abort();
}

export function newConversation(): void {
  // 递增两个序号：在途的生成与会话加载都作废，不能把旧内容写进新会话
  runSeq++;
  loadSeq++;
  continuation.cancelLookup();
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
    editingId: null,
    continuingId: null,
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
    continuation.cancelLookup();
    controller?.abort();
    controller = null;
    resetStream();
    commit({ pending: false, editingId: null, continuingId: null });
  }
  if (state.conversationId === convId && state.messages.length) return;

  const loadId = ++loadSeq;
  // 加载期间保留上一份消息，避免中间态闪一下空列表
  commit({ isLoadingConversation: true });
  try {
    // 用量是增强信息：读不到也照常打开会话，图标显示空态
    const [page, usage] = await Promise.all([listMessages(convId), getConversationUsage(convId).catch(() => null)]);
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
      editingId: null,
      continuingId: null,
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
      editingId: null,
      continuingId: null,
    });
  }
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
