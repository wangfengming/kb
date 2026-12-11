import type { TracePayload } from "@/api/types";

import type { ChatState } from "./types";
import { isPersistedId } from "./utils";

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
    if (!isPersistedId(messageId)) return Promise.resolve();
    deps.commit({ continuingId: messageId, pending: true, error: null, editingId: null });
    return deps.runStream("", { continueMessageId: messageId });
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

  return { start, finish, finishStopped };
}
