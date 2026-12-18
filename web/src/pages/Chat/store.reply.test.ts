import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, jest } from "@jest/globals";

import { getConversationUsage, listMessages, streamChat } from "@/api/client";
import { page, row, usage } from "./store.fixtures";
import {
  continueAnswer,
  loadConversation,
  newConversation,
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

describe("Chat store 问答重试与续写", () => {
  beforeEach(() => {
    jest.resetAllMocks();
    jest.useFakeTimers();
    newConversation();
  });

  afterEach(() => {
    cleanup();
    jest.useRealTimers();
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

  it("刚停止后直接续写：旧回答仍在历史中时也能找到半截回答", async () => {
    listMock.mockResolvedValue(
      page(false, row(11, "user", "长问题"), row(12, "assistant", "旧回答"), {
        ...row(13, "assistant", "第一段"),
        stopped: true,
      }),
    );
    streamMock.mockImplementationOnce((_body, onEvent, signal) => {
      onEvent({ type: "session", conversation_id: "conv-1" });
      onEvent({ type: "user", message_id: 11 });
      onEvent({ type: "token", text: "第一段" });
      return new Promise((_resolve, reject) => {
        signal.addEventListener("abort", () => reject(new Error("请求已中断")));
      });
    });
    const { result } = renderHook(() => useChat());
    let running!: Promise<void>;
    await act(async () => {
      running = sendMessage("长问题");
    });
    act(stopStreaming);
    await act(async () => {
      await running;
    });

    streamMock.mockImplementationOnce(async (_body, onEvent) => {
      onEvent({ type: "done", content: "第一段和第二段", message_id: 13 });
    });
    await act(async () => {
      await continueAnswer(result.current.messages[1].id);
    });

    expect(listMock).toHaveBeenCalledWith("conv-1", undefined, 50, expect.any(AbortSignal));
    expect(streamMock.mock.lastCall?.[0]).toMatchObject({ conversation_id: "conv-1", continue_message_id: 13 });
    expect(result.current.messages[1]).toMatchObject({ id: "13", content: "第一段和第二段", stopped: undefined });
  });

  it.each(["手动停止", "回查超时"])("%s 后退出续写等待，再次续写仍可用", async (reason) => {
    streamMock.mockImplementationOnce((_body, onEvent, signal) => {
      onEvent({ type: "session", conversation_id: "conv-1" });
      onEvent({ type: "user", message_id: 11 });
      onEvent({ type: "token", text: "第一段" });
      return new Promise((_resolve, reject) => {
        signal.addEventListener("abort", () => reject(new Error("请求已中断")));
      });
    });
    listMock.mockImplementationOnce(
      (_id, _before, _limit, signal) =>
        new Promise((_resolve, reject) => {
          signal?.addEventListener("abort", () => reject(new Error("回查已中断")));
        }),
    );
    const { result } = renderHook(() => useChat());
    await act(async () => {
      const running = sendMessage("长问题");
      stopStreaming();
      await running;
    });

    await act(async () => {
      const lookup = continueAnswer(result.current.messages[1].id);
      if (reason === "手动停止") stopStreaming();
      else await jest.advanceTimersByTimeAsync(3000);
      await lookup;
    });

    expect(listMock.mock.calls[0][3]?.aborted).toBe(true);
    expect(result.current.pending).toBe(false);
    expect(streamMock).toHaveBeenCalledTimes(1);
    listMock.mockResolvedValue(
      page(false, row(11, "user", "长问题"), { ...row(12, "assistant", "第一段"), stopped: true }),
    );
    streamMock.mockImplementationOnce(async (_body, onEvent) => {
      onEvent({ type: "done", content: "第一段和第二段", message_id: 12 });
    });
    await act(async () => continueAnswer(result.current.messages[1].id));
    expect(streamMock.mock.lastCall?.[0]).toMatchObject({ continue_message_id: 12 });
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
    streamMock.mockImplementationOnce((_body, onEvent, signal) => {
      onEvent({ type: "user", message_id: 1 });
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

  it("压缩失败后重试未保存的提问，仍按新提问发送", async () => {
    listMock.mockResolvedValue(page(false, row(1, "user", "旧问题"), row(2, "assistant", "旧回答")));
    usageMock.mockResolvedValue(usage);
    const { result } = renderHook(() => useChat());
    await act(async () => loadConversation("conv-1"));

    streamMock.mockImplementationOnce(async (_body, onEvent) => {
      onEvent({ type: "error", message: "上下文压缩失败" });
    });
    await act(async () => sendMessage("新问题"));

    streamMock.mockImplementationOnce(async (_body, onEvent) => {
      onEvent({ type: "user", message_id: 3 });
      onEvent({ type: "done", content: "新回答" });
    });
    await act(async () => regenerate());

    expect(streamMock.mock.calls[1][0]).toMatchObject({ message: "新问题", regenerate: false });
    expect(result.current.messages.map(({ content }) => content)).toEqual(["旧问题", "旧回答", "新问题", "新回答"]);
    expect(result.current.messages[2].id).toBe("3");
  });

  it.each(["编辑重发", "重新生成"])("%s 遇到压缩失败时保留既有问答", async (action) => {
    listMock.mockResolvedValue(page(false, row(1, "user", "旧问题"), row(2, "assistant", "旧回答")));
    usageMock.mockResolvedValue(usage);
    const { result } = renderHook(() => useChat());
    await act(async () => loadConversation("conv-1"));

    streamMock.mockImplementationOnce(async (_body, onEvent) => {
      onEvent({ type: "error", message: "上下文压缩失败" });
    });
    if (action === "编辑重发") {
      act(() => startEdit("1"));
      await act(async () => sendEdited("新问题"));
    } else {
      await act(async () => regenerate());
    }

    expect(result.current.messages.map(({ content }) => content)).toEqual(["旧问题", "旧回答"]);
    expect(result.current.error).toBe("上下文压缩失败");
    expect(result.current.pending).toBe(false);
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
});
