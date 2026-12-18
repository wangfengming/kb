import { listMessages } from "@/api/client";
import type { TracePayload } from "@/api/types";

import type { ChatState, Message } from "./types";
import { isPersistedId, lastUserIndex, toMessage } from "./utils";

const LOOKUP_TIMEOUT_MS = 3000;
const LOOKUP_INTERVAL_MS = 250;

interface Deps {
  read: () => ChatState;
  commit: (next: Partial<ChatState>) => void;
  runStream: (message: string, options: { continueMessageId?: string }) => Promise<void>;
  endStream: (finalText?: string) => void;
  getStreamText: () => string;
  getStreamTrace: () => TracePayload | null;
}

/**
 * 续写动作：开始、完成、中途停止。
 *
 * 依赖由 store 注入，避免这里反向 import 会话状态的内部写入函数；
 * 正文如何增长由消息自己的叶子组件订阅流式状态完成。
 */
export function createContinuation(deps: Deps) {
  let lookup: AbortController | null = null;

  function start(messageId: string): Promise<void> {
    const { messages, pending, isLoadingConversation } = deps.read();
    if (pending || isLoadingConversation) return Promise.resolve();
    const index = messages.findIndex((item) => item.id === messageId);
    const target = index >= 0 ? messages[index] : null;
    // 只能是最后一条、用户停止过、带正文的持久化回答
    if (index !== messages.length - 1 || !target) return Promise.resolve();
    if (target.role !== "assistant" || !target.stopped || !target.content.trim()) {
      return Promise.resolve();
    }
    if (!isPersistedId(messageId)) return resolveStopped(target);
    deps.commit({ continuingId: messageId, pending: true, error: null, editingId: null });
    return deps.runStream("", { continueMessageId: messageId });
  }

  /** 断流后，服务端需要一点时间把半截回答写入历史。 */
  async function resolveStopped(target: Message): Promise<void> {
    const { conversationId, messages } = deps.read();
    const questionId = messages[lastUserIndex(messages)]?.id;
    if (!conversationId || !questionId || !isPersistedId(questionId)) return;

    const request = new AbortController();
    lookup = request;
    deps.commit({ pending: true, error: null });
    const saved = await findStopped(conversationId, questionId, target, request);
    if (lookup !== request) return;
    lookup = null;
    if (!saved) {
      deps.commit({ pending: false, error: "暂未读取到已停止的回答，请再试一次" });
      return;
    }
    const current = deps.read();
    deps.commit({ messages: [...current.messages.slice(0, -1), saved], continuingId: saved.id, editingId: null });
    await deps.runStream("", { continueMessageId: saved.id });
  }

  function cancelLookup(): boolean {
    if (!lookup) return false;
    lookup.abort();
    lookup = null;
    deps.commit({ pending: false });
    return true;
  }

  /** 续写完成：替换那条回答的正文与轨迹，清掉「已停止」 */
  function finish(content: string): void {
    const { continuingId, messages } = deps.read();
    const trace = deps.getStreamTrace();
    deps.endStream(content);
    deps.commit({
      messages: messages.map((message) =>
        message.id === continuingId
          ? { ...message, content, stopped: undefined, steps: trace?.steps ?? message.steps }
          : message,
      ),
      continuingId: null,
    });
  }

  /** 续写被停止：保留已经续出来的那段，仍标记为可继续 */
  function finishStopped(): void {
    const { continuingId, messages } = deps.read();
    const text = deps.getStreamText();
    deps.endStream(text);
    if (!continuingId || !text) {
      deps.commit({ continuingId: null });
      return;
    }
    deps.commit({
      messages: messages.map((message) =>
        message.id === continuingId ? { ...message, content: message.content + text, stopped: true } : message,
      ),
      continuingId: null,
    });
  }

  return { start, cancelLookup, finish, finishStopped };
}

async function findStopped(
  conversationId: string,
  questionId: string,
  local: Message,
  request: AbortController,
): Promise<Message | null> {
  const { signal } = request;
  const timeout = window.setTimeout(() => request.abort(), LOOKUP_TIMEOUT_MS);
  try {
    while (!signal.aborted) {
      try {
        const page = await listMessages(conversationId, undefined, 50, signal);
        const saved = page.messages.at(-1);
        if (
          saved?.role === "assistant" &&
          saved.stopped &&
          saved.content &&
          (saved.content.startsWith(local.content) || local.content.startsWith(saved.content)) &&
          (await matchesQuestion(conversationId, questionId, page, signal))
        ) {
          return toMessage(saved);
        }
      } catch {
        // 回查可能早于断流写库，短间隔重试直到超时或取消。
      }
      if (!signal.aborted) await waitForLookup(signal);
    }
    return null;
  } finally {
    window.clearTimeout(timeout);
  }
}

async function matchesQuestion(
  conversationId: string,
  questionId: string,
  page: Awaited<ReturnType<typeof listMessages>>,
  signal: AbortSignal,
): Promise<boolean> {
  // 停止重新生成时，原回答仍在服务端。以最后一条提问为界核对归属。
  while (!signal.aborted) {
    const question = page.messages[lastUserIndex(page.messages)];
    if (question) return String(question.id) === questionId;
    const first = page.messages[0];
    if (!page.has_more || !first || first.id <= Number(questionId)) return false;
    page = await listMessages(conversationId, first.id, 50, signal);
  }
  return false;
}

function waitForLookup(signal: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    const finish = () => {
      window.clearTimeout(timer);
      signal.removeEventListener("abort", finish);
      resolve();
    };
    const timer = window.setTimeout(finish, LOOKUP_INTERVAL_MS);
    signal.addEventListener("abort", finish, { once: true });
  });
}
