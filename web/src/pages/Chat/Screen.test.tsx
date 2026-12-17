import { act, fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, jest } from "@jest/globals";
import { MemoryRouter, Route, Routes, useNavigate } from "react-router-dom";

import type { Source } from "@/api/types";

import * as store from "./store";
import { ChatScreen } from "./Screen";

jest.mock("./store", () => ({
  useChat: jest.fn(),
  loadConversation: jest.fn(),
  loadHealth: jest.fn(),
  loadOlder: jest.fn(),
  newConversation: jest.fn(),
  onConversationCreated: jest.fn(() => () => undefined),
  regenerate: jest.fn(),
  continueAnswer: jest.fn(),
  sendMessage: jest.fn(),
  setWebMode: jest.fn(),
  stopStreaming: jest.fn(),
}));

jest.mock("./components/ConversationNav/ChatSidebar", () => ({
  ChatSidebar: (props: { onNewChat: () => void }) => <button onClick={props.onNewChat}>开启新对话</button>,
}));
jest.mock("./components/Composer/Composer", () => {
  const { useState } = jest.requireActual<typeof import("react")>("react");
  return {
    Composer: () => {
      const [draft, setDraft] = useState("");
      return <input aria-label="提问草稿" value={draft} onChange={(event) => setDraft(event.target.value)} />;
    },
  };
});
jest.mock("./components/Conversation/MessageList", () => ({
  MessageList: (props: { onShowSources: (messageId: string) => void }) => (
    <button onClick={() => props.onShowSources("message-1")}>查看引用</button>
  ),
}));
jest.mock("./components/Sources/SourcePanel", () => ({
  SourcePanel: (props: { sources: Source[] }) => <div>引用面板 {props.sources.length}</div>,
}));
jest.mock("./components/Conversation/TurnIndicator", () => ({ TurnIndicator: () => null }));

const storeMock = jest.mocked(store);
const source: Source = { index: 1, source_type: "document" };

function renderScreen(path: string): void {
  render(
    <MemoryRouter initialEntries={[path]}>
      <BackButton />
      <Routes>
        <Route path="/chat/:convId" element={<ChatScreen />} />
        <Route path="/chat" element={<ChatScreen />} />
      </Routes>
    </MemoryRouter>,
  );
}

function BackButton() {
  const navigate = useNavigate();
  return <button onClick={() => navigate(-1)}>返回上一页</button>;
}

describe("ChatScreen", () => {
  beforeEach(() => {
    jest.clearAllMocks();
    storeMock.onConversationCreated.mockImplementation(() => () => undefined);
  });

  it("在输入框上方显示上下文压缩失败，并允许重试未回答的提问", () => {
    storeMock.useChat.mockReturnValue({
      conversationId: "conversation-1",
      messages: [{ id: "message-1", role: "user", content: "继续上次的话题" }],
      pending: false,
      error: "上下文压缩失败",
      webMode: "off",
      isWebSearchAvailable: false,
      hasOlder: false,
      isLoadingOlder: false,
      isLoadingConversation: false,
      usage: null,
      editingId: null,
      continuingId: null,
    });
    renderScreen("/chat/conversation-1");

    expect(screen.getByRole("alert").textContent).toBe("上下文压缩失败");
    fireEvent.click(screen.getByRole("button", { name: "重试回答" }));
    expect(storeMock.regenerate).toHaveBeenCalledTimes(1);
  });

  it("路由离开当前会话时，引用面板随地址失效，不依赖 store 状态重置", () => {
    storeMock.useChat.mockReturnValue({
      conversationId: "conversation-1",
      messages: [{ id: "message-1", role: "assistant", content: "回答", sources: [source] }],
      pending: false,
      error: null,
      webMode: "off",
      isWebSearchAvailable: false,
      hasOlder: false,
      isLoadingOlder: false,
      isLoadingConversation: false,
      usage: null,
      editingId: null,
      continuingId: null,
    });
    renderScreen("/chat/conversation-1");

    fireEvent.click(screen.getByText("查看引用"));
    expect(screen.getByText("引用面板 1")).toBeTruthy();

    fireEvent.click(screen.getByText("开启新对话"));
    expect(storeMock.newConversation).toHaveBeenCalled();
    expect(screen.queryByText("引用面板 1")).toBeNull();

    fireEvent.click(screen.getByText("返回上一页"));
    expect(screen.queryByText("引用面板 1")).toBeNull();
  });

  it("首轮会话 id 出现时，输入框草稿不因消息区重建而丢失", () => {
    storeMock.useChat.mockReturnValue({
      conversationId: null,
      messages: [],
      pending: true,
      error: null,
      webMode: "off",
      isWebSearchAvailable: false,
      hasOlder: false,
      isLoadingOlder: false,
      isLoadingConversation: false,
      usage: null,
      editingId: null,
      continuingId: null,
    });
    renderScreen("/chat");

    fireEvent.change(screen.getByLabelText("提问草稿"), { target: { value: "下一条问题" } });
    const onCreated = storeMock.onConversationCreated.mock.calls[0][0] as (id: string) => void;
    act(() => onCreated("conversation-created"));

    expect((screen.getByLabelText("提问草稿") as HTMLInputElement).value).toBe("下一条问题");
  });
});
