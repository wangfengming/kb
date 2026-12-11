import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, jest } from "@jest/globals";

import { getConversationUsage, listMessages, streamChat } from "@/api/client";
import type { ChatMeta, ConversationUsage, MessagePage, MessageRow, StreamEvent } from "@/api/types";

import { applyTitle, upsertConversation } from "./conversations";
import { useStream } from "./stream";
import {
  continueAnswer,
  loadConversation,
  loadOlder,
  newConversation,
  onConversationCreated,
  regenerate,
  sendEdited,
  sendMessage,
  startEdit,
  stopStreaming,
  useChat,
} from "./store";

jest.mock("@/api/client", () => ({
  getConversationUsage: jest.fn(),
  getHealth: jest.fn(),
  listMessages: jest.fn(),
  streamChat: jest.fn(),
}));
jest.mock("./conversations", () => ({ applyTitle: jest.fn(), upsertConversation: jest.fn() }));

const usageMock = jest.mocked(getConversationUsage);
const listMock = jest.mocked(listMessages);
const streamMock = jest.mocked(streamChat);
const upsertMock = jest.mocked(upsertConversation);
const applyTitleMock = jest.mocked(applyTitle);

const meta: ChatMeta = {
  route: "kb",
  reason: "命中知识库",
  confidence: 0.9,
  probe_top1: 0.8,
  degraded: null,
  sources: [{ index: 1, source_type: "document", doc_name: "使用手册" }],
};

const usage: ConversationUsage = {
  context: { used_tokens: 10, compaction_at_tokens: 100, hard_ceiling_tokens: 200, remaining_tokens: 190, ratio: 0.1 },
  cumulative: { input_tokens: 10, output_tokens: 5, cache_hit_tokens: 4, cache_miss_tokens: 6, cache_hit_ratio: 0.4 },
};

function row(id: number, role: "user" | "assistant", content: string): MessageRow {
  return {
    id,
    role,
    content,
    route: "kb",
    sources: null,
    trace: null,
    created_at: "2026-12-10T10:00:00Z",
    stopped: false,
  };
}

function page(has_more: boolean, ...messages: MessageRow[]): MessagePage {
  return { messages, has_more };
}

/** 让 streamChat 的回调、catch、finally 依次跑完 */
async function flushAsync(): Promise<void> {
  for (let round = 0; round < 10; round += 1) {
    await Promise.resolve();
  }
}

describe("Chat store", () => {
  beforeEach(() => {
    jest.resetAllMocks();
    jest.useFakeTimers();
    newConversation();
  });

  afterEach(() => {
    cleanup();
    jest.useRealTimers();
  });

  it("发送消息：建会话、落用户消息、按 meta 与 done 定稿回答", async () => {
    streamMock.mockImplementation(async (_body, onEvent) => {
      onEvent({ type: "session", conversation_id: "conv-1" });
      onEvent({ type: "meta", meta });
      onEvent({ type: "token", text: "第一段" });
      onEvent({ type: "usage", usage });
      onEvent({ type: "done", content: "完整回答" });
    });
    const created: string[] = [];
    const offCreated = onConversationCreated((id) => created.push(id));
    const { result } = renderHook(() => useChat());

    await act(async () => {
      await sendMessage("什么是知识库");
    });

    expect(result.current.messages.map((message) => [message.role, message.content])).toEqual([
      ["user", "什么是知识库"],
      ["assistant", "完整回答"],
    ]);
    expect(result.current.pending).toBe(false);
    expect(result.current.conversationId).toBe("conv-1");
    expect(result.current.messages[1].sources).toEqual(meta.sources);
    expect(result.current.messages[1].route).toBe("kb");
    expect(result.current.messages[1].createdAt).toEqual(expect.any(String));
    expect(result.current.usage).toEqual(usage);
    expect(upsertMock).toHaveBeenCalledWith("conv-1");
    expect(created).toEqual(["conv-1"]);
    expect(streamMock.mock.calls[0][0]).toMatchObject({
      message: "什么是知识库",
      conversation_id: null,
      regenerate: false,
    });
    offCreated();
  });

  it("起名回来只更新标题，不改消息", async () => {
    streamMock.mockImplementation(async (_body, onEvent) => {
      onEvent({ type: "session", conversation_id: "conv-1" });
      onEvent({ type: "title", conversation_id: "conv-1", title: "差旅报销标准与时限" });
      onEvent({ type: "done", content: "回答" });
    });
    const { result } = renderHook(() => useChat());

    await act(async () => {
      await sendMessage("住宿标准是多少");
    });

    expect(upsertMock).toHaveBeenCalledWith("conv-1");
    expect(applyTitleMock).toHaveBeenCalledWith("conv-1", "差旅报销标准与时限");
    expect(result.current.messages.map((message) => message.content)).toEqual(["住宿标准是多少", "回答"]);
  });

  it("done 之后补推的标题也会更新侧栏", async () => {
    // 起名比回答慢时，服务端在 done 之后补发 title；前端不能因为回答已定稿就丢掉这个事件
    streamMock.mockImplementation(async (_body, onEvent) => {
      onEvent({ type: "session", conversation_id: "conv-1" });
      onEvent({ type: "done", content: "回答" });
      onEvent({ type: "title", conversation_id: "conv-1", title: "差旅报销标准与时限" });
    });
    const { result } = renderHook(() => useChat());

    await act(async () => {
      await sendMessage("住宿标准是多少");
    });

    expect(applyTitleMock).toHaveBeenCalledWith("conv-1", "差旅报销标准与时限");
    expect(result.current.pending).toBe(false);
  });

  it("done 之后再点停止：回答已定稿，不重复写一条", async () => {
    // 补推标题会让流在 done 之后多停留一会儿，这段时间里停止按钮还在
    streamMock.mockImplementationOnce((_body, onEvent, signal) => {
      onEvent({ type: "session", conversation_id: "conv-1" });
      onEvent({ type: "done", content: "回答" });
      const pending = new Promise<void>((resolve, reject) => {
        signal.addEventListener("abort", () => reject(new Error("请求已中断")));
        // 没有中止时，模拟服务端补推完标题后正常结束流
        void Promise.resolve().then(resolve);
      });
      stopStreaming();
      return pending;
    });
    const { result } = renderHook(() => useChat());

    await act(async () => {
      await sendMessage("住宿标准是多少");
    });

    expect(result.current.messages.map((message) => [message.role, message.content])).toEqual([
      ["user", "住宿标准是多少"],
      ["assistant", "回答"],
    ]);
  });

  it("done 之后点停止，不会掐掉补推标题的流", async () => {
    streamMock.mockImplementationOnce((_body, onEvent, signal) => {
      onEvent({ type: "session", conversation_id: "conv-1" });
      onEvent({ type: "done", content: "回答" });
      const pending = new Promise<void>((resolve, reject) => {
        signal.addEventListener("abort", () => reject(new Error("请求已中断")));
        // 连接被中止后服务端不会再推；正常结束时才补发标题
        void Promise.resolve().then(() => {
          if (signal.aborted) return;
          onEvent({ type: "title", conversation_id: "conv-1", title: "差旅报销标准与时限" });
          resolve();
        });
      });
      stopStreaming();
      return pending;
    });
    renderHook(() => useChat());

    await act(async () => {
      await sendMessage("住宿标准是多少");
    });

    expect(applyTitleMock).toHaveBeenCalledWith("conv-1", "差旅报销标准与时限");
  });

  it("停止生成：中断请求，已收到的内容定稿成「已停止」回答", async () => {
    let emitEvent!: (event: StreamEvent) => void;
    streamMock.mockImplementationOnce((_body, onEvent, signal) => {
      emitEvent = onEvent;
      return new Promise((_resolve, reject) => {
        signal.addEventListener("abort", () => reject(new Error("请求已中断")));
      });
    });
    const { result } = renderHook(() => useChat());
    const stream = renderHook(() => useStream());
    let streaming!: Promise<void>;
    await act(async () => {
      streaming = sendMessage("长问题");
    });
    expect(result.current.pending).toBe(true);

    act(() => {
      emitEvent({ type: "token", text: "写到一半" });
      stopStreaming();
    });
    await act(async () => {
      await streaming;
    });

    expect(result.current.pending).toBe(false);
    expect(result.current.error).toBeNull();
    expect(result.current.messages.map((message) => [message.role, message.content, message.stopped])).toEqual([
      ["user", "长问题", undefined],
      ["assistant", "写到一半", true],
    ]);
    expect(stream.result.current).toEqual({ active: false, text: "写到一半", meta: null, trace: null });
  });

  it("续写被停止的回答：带 continue_message_id，内容续在原气泡里", async () => {
    listMock.mockResolvedValue(
      page(false, row(1, "user", "长问题"), { ...row(2, "assistant", "写到一半"), stopped: true }),
    );
    usageMock.mockResolvedValue(usage);
    const { result } = renderHook(() => useChat());
    await act(async () => {
      await loadConversation("conv-1");
    });

    streamMock.mockImplementationOnce(async (_body, onEvent) => {
      onEvent({ type: "token", text: "，后半段" });
      onEvent({ type: "done", content: "写到一半，后半段", message_id: 2 });
    });
    await act(async () => {
      await continueAnswer("2");
    });

    expect(streamMock.mock.calls[0][0]).toMatchObject({
      message: "",
      conversation_id: "conv-1",
      continue_message_id: 2,
    });
    expect(result.current.messages).toHaveLength(2);
    expect(result.current.messages[1]).toMatchObject({
      content: "写到一半，后半段",
      stopped: undefined,
    });
    expect(result.current.pending).toBe(false);
  });

  it("续写中途停止：已续出的内容留在原回答上并保持可继续", async () => {
    listMock.mockResolvedValue(
      page(false, row(1, "user", "长问题"), { ...row(2, "assistant", "写到一半"), stopped: true }),
    );
    usageMock.mockResolvedValue(usage);
    const { result } = renderHook(() => useChat());
    await act(async () => {
      await loadConversation("conv-1");
    });

    streamMock.mockImplementationOnce((_body, onEvent, signal) => {
      onEvent({ type: "token", text: "，后半段" });
      return new Promise((_resolve, reject) => {
        signal.addEventListener("abort", () => reject(new Error("请求已中断")));
      });
    });
    let running!: Promise<void>;
    await act(async () => {
      running = continueAnswer("2");
    });
    act(() => {
      stopStreaming();
    });
    await act(async () => {
      await running;
    });

    expect(result.current.messages[1]).toMatchObject({
      content: "写到一半，后半段",
      stopped: true,
    });
    expect(result.current.pending).toBe(false);
  });

  it("服务端返回 error：气泡收尾，不留光标", async () => {
    streamMock.mockImplementationOnce(async (_body, onEvent) => {
      onEvent({ type: "session", conversation_id: "conv-1" });
      onEvent({ type: "token", text: "半截" });
      onEvent({ type: "error", message: "模型超时" });
    });
    const { result } = renderHook(() => useChat());
    const stream = renderHook(() => useStream());

    await act(async () => {
      await sendMessage("问题");
    });

    expect(result.current.error).toBe("模型超时");
    expect(result.current.pending).toBe(false);
    expect(stream.result.current.active).toBe(false);
    expect(result.current.messages.map((message) => message.role)).toEqual(["user"]);
  });

  it("续写失败：原回答保持原样并清掉续写状态", async () => {
    listMock.mockResolvedValue(
      page(false, row(1, "user", "长问题"), { ...row(2, "assistant", "写到一半"), stopped: true }),
    );
    usageMock.mockResolvedValue(usage);
    const { result } = renderHook(() => useChat());
    await act(async () => {
      await loadConversation("conv-1");
    });

    streamMock.mockImplementationOnce(async (_body, onEvent) => {
      onEvent({ type: "token", text: "，没写完" });
      onEvent({ type: "error", message: "模型超时" });
    });
    await act(async () => {
      await continueAnswer("2");
    });

    expect(result.current.messages[1]).toMatchObject({
      content: "写到一半",
      stopped: true,
    });
    expect(result.current.continuingId).toBeNull();
    expect(result.current.error).toBe("模型超时");
  });

  it("停止后重新回答：沿用那条提问，不追加重复的用户消息", async () => {
    streamMock.mockImplementationOnce((_body, _onEvent, signal) => {
      return new Promise((_resolve, reject) => {
        signal.addEventListener("abort", () => reject(new Error("请求已中断")));
      });
    });
    const { result } = renderHook(() => useChat());
    let streaming!: Promise<void>;
    await act(async () => {
      streaming = sendMessage("被打断的问题");
    });
    act(() => {
      stopStreaming();
    });
    await act(async () => {
      await streaming;
    });
    expect(result.current.messages.map((message) => [message.role, message.content])).toEqual([
      ["user", "被打断的问题"],
    ]);

    streamMock.mockImplementationOnce(async (_body, onEvent) => {
      onEvent({ type: "done", content: "这次回答完整" });
    });
    await act(async () => {
      await regenerate();
    });

    expect(result.current.messages.map((message) => [message.role, message.content])).toEqual([
      ["user", "被打断的问题"],
      ["assistant", "这次回答完整"],
    ]);
    expect(streamMock.mock.calls[1][0]).toMatchObject({
      message: "被打断的问题",
      regenerate: true,
    });
  });

  it("提问落库后把本地 id 换成服务端 id", async () => {
    streamMock.mockImplementation(async (_body, onEvent) => {
      onEvent({ type: "session", conversation_id: "conv-1" });
      onEvent({ type: "user", message_id: 42 });
      onEvent({ type: "done", content: "回答" });
    });
    const { result } = renderHook(() => useChat());

    await act(async () => {
      await sendMessage("问题");
    });

    expect(result.current.messages[0].id).toBe("42");
    expect(result.current.messages[0].role).toBe("user");
  });

  it("编辑最后一条提问：截断旧回答并用 edit_message_id 重发", async () => {
    listMock.mockResolvedValue(page(false, row(1, "user", "旧问题"), row(2, "assistant", "旧回答")));
    usageMock.mockResolvedValue(usage);
    const { result } = renderHook(() => useChat());
    await act(async () => {
      await loadConversation("conv-1");
    });

    act(() => startEdit("1"));
    expect(result.current.editingId).toBe("1");
    expect(result.current.messages[0].createdAt).toBe("2026-12-10T10:00:00Z");

    streamMock.mockImplementation(async (_body, onEvent) => {
      onEvent({ type: "session", conversation_id: "conv-1" });
      onEvent({ type: "user", message_id: 3 });
      onEvent({ type: "done", content: "新回答" });
    });
    await act(async () => {
      await sendEdited("新问题");
    });

    expect(result.current.messages.map((message) => [message.role, message.content])).toEqual([
      ["user", "新问题"],
      ["assistant", "新回答"],
    ]);
    expect(result.current.messages[0].id).toBe("3");
    expect(result.current.editingId).toBeNull();
    expect(streamMock.mock.calls[0][0]).toMatchObject({
      message: "新问题",
      conversation_id: "conv-1",
      regenerate: false,
      edit_message_id: 1,
    });
  });

  it("生成中切换会话：旧流的事件与失败都被丢弃", async () => {
    let emitOld!: (event: StreamEvent) => void;
    streamMock.mockImplementationOnce((_body, onEvent, signal) => {
      emitOld = onEvent;
      return new Promise((_resolve, reject) => {
        signal.addEventListener("abort", () => reject(new Error("请求已中断")));
      });
    });
    listMock.mockResolvedValue(page(false, row(2, "user", "新会话问题"), row(1, "assistant", "新会话回答")));
    usageMock.mockResolvedValue(usage);
    const { result } = renderHook(() => useChat());
    let streaming!: Promise<void>;
    await act(async () => {
      streaming = sendMessage("旧问题");
    });

    await act(async () => {
      const loading = loadConversation("conv-2");
      await streaming;
      emitOld({ type: "done", content: "迟到的回答" });
      await loading;
      await flushAsync();
    });

    expect(result.current.conversationId).toBe("conv-2");
    expect(result.current.messages.map((message) => message.content)).toEqual(["新会话问题", "新会话回答"]);
    expect(result.current.error).toBeNull();
    expect(result.current.pending).toBe(false);
  });

  it("重新生成：丢弃末尾回答，用原问题再请求", async () => {
    listMock.mockResolvedValue(
      page(false, row(1, "user", "问题"), row(2, "assistant", "第一次回答"), row(3, "assistant", "追加回答")),
    );
    usageMock.mockResolvedValue(usage);
    streamMock.mockImplementation(async (_body, onEvent) => {
      onEvent({ type: "session", conversation_id: "conv-1" });
      onEvent({ type: "done", content: "第二次回答" });
    });
    const { result } = renderHook(() => useChat());
    await act(async () => {
      await loadConversation("conv-1");
    });

    await act(async () => {
      await regenerate();
    });

    expect(result.current.messages.map((message) => [message.role, message.content])).toEqual([
      ["user", "问题"],
      ["assistant", "第二次回答"],
    ]);
    expect(streamMock.mock.calls[0][0]).toMatchObject({
      message: "问题",
      conversation_id: "conv-1",
      regenerate: true,
    });
  });

  it("连续切换会话：迟到的第一份历史被丢弃", async () => {
    let resolveFirst!: (value: MessagePage) => void;
    usageMock.mockResolvedValue(usage);
    listMock.mockImplementation((convId: string) => {
      if (convId === "conv-1") {
        return new Promise((resolve) => {
          resolveFirst = resolve;
        });
      }
      return Promise.resolve(page(false, row(1, "assistant", "第二份回答")));
    });
    const { result } = renderHook(() => useChat());

    let first!: Promise<void>;
    let second!: Promise<void>;
    await act(async () => {
      first = loadConversation("conv-1");
      second = loadConversation("conv-2");
      await second;
    });
    expect(result.current.conversationId).toBe("conv-2");
    expect(result.current.isLoadingConversation).toBe(false);

    await act(async () => {
      resolveFirst(page(false, row(9, "assistant", "过期回答")));
      await first;
    });
    expect(result.current.messages.map((message) => message.content)).toEqual(["第二份回答"]);
  });

  it("会话加载失败时状态对齐地址：清空消息并报错", async () => {
    listMock.mockRejectedValueOnce(new Error("boom"));
    usageMock.mockResolvedValue(usage);
    const { result } = renderHook(() => useChat());

    await act(async () => {
      await loadConversation("conv-broken");
    });

    expect(result.current.conversationId).toBe("conv-broken");
    expect(result.current.messages).toEqual([]);
    expect(result.current.error).toBe("会话加载失败");
    expect(result.current.isLoadingConversation).toBe(false);
    expect(result.current.usage).toBeNull();
  });

  it("向上翻页期间新建会话：这一页不拼进新会话", async () => {
    listMock.mockResolvedValueOnce(page(true, row(5, "user", "最新问题"), row(4, "assistant", "最新回答")));
    usageMock.mockResolvedValue(usage);
    let resolveOlder!: (value: MessagePage) => void;
    listMock.mockImplementationOnce(() => {
      return new Promise((resolve) => {
        resolveOlder = resolve;
      });
    });
    const { result } = renderHook(() => useChat());
    await act(async () => {
      await loadConversation("conv-1");
    });
    expect(result.current.hasOlder).toBe(true);

    let older!: Promise<void>;
    await act(async () => {
      older = loadOlder();
    });
    act(() => {
      newConversation();
    });
    await act(async () => {
      resolveOlder(page(false, row(1, "user", "更早问题")));
      await older;
    });

    expect(result.current.conversationId).toBeNull();
    expect(result.current.messages).toEqual([]);
    expect(result.current.error).toBeNull();
    expect(result.current.isLoadingOlder).toBe(false);
  });
});
