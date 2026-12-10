import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, jest } from "@jest/globals";
import { MemoryRouter } from "react-router-dom";

import type { ConversationRow } from "@/api/types";

import { searchConversations } from "../../conversations";
import { SearchDialog } from "./SearchDialog";

jest.mock("../../conversations", () => ({ searchConversations: jest.fn() }));

const searchMock = jest.mocked(searchConversations);

function row(id: string, title: string): ConversationRow {
  return {
    id,
    title,
    message_count: 1,
    last_active_at: "2026-12-10T10:00:00Z",
    snippet: null,
  };
}

function renderDialog(): void {
  render(
    <MemoryRouter>
      <SearchDialog onClose={jest.fn()} />
    </MemoryRouter>,
  );
}

describe("SearchDialog", () => {
  beforeEach(() => {
    jest.useFakeTimers();
    searchMock.mockReset();
  });

  afterEach(() => {
    jest.useRealTimers();
  });

  it("输入事件直接驱动防抖搜索，清空时同步清空结果", async () => {
    searchMock.mockResolvedValue([row("1", "知识库会话")]);
    renderDialog();

    fireEvent.change(screen.getByPlaceholderText("搜索会话"), { target: { value: "知识库" } });
    await act(async () => {
      jest.advanceTimersByTime(200);
      await Promise.resolve();
    });

    expect(searchMock).toHaveBeenCalledWith("知识库");
    expect(screen.getByText("知识库会话")).toBeTruthy();

    fireEvent.change(screen.getByPlaceholderText("搜索会话"), { target: { value: " " } });

    expect(screen.queryByText("知识库会话")).toBeNull();
    expect(screen.getByText("输入关键词，搜索会话标题与消息内容。")).toBeTruthy();
    expect(searchMock).toHaveBeenCalledTimes(1);
  });

  it("连续输入时丢弃旧请求，只展示最后一次关键词的结果", async () => {
    let resolveFirst!: (rows: ConversationRow[]) => void;
    searchMock.mockReturnValueOnce(
      new Promise((resolve) => {
        resolveFirst = resolve;
      }),
    );
    searchMock.mockResolvedValueOnce([row("2", "第二次搜索")]);
    renderDialog();

    fireEvent.change(screen.getByPlaceholderText("搜索会话"), { target: { value: "第一次" } });
    await act(() => {
      jest.advanceTimersByTime(200);
    });
    fireEvent.change(screen.getByPlaceholderText("搜索会话"), { target: { value: "第二次" } });

    await act(async () => {
      resolveFirst([row("1", "过期结果")]);
      await Promise.resolve();
    });
    expect(screen.queryByText("过期结果")).toBeNull();

    await act(async () => {
      jest.advanceTimersByTime(200);
      await Promise.resolve();
    });

    expect(searchMock).toHaveBeenNthCalledWith(1, "第一次");
    expect(searchMock).toHaveBeenNthCalledWith(2, "第二次");
    expect(screen.getByText("第二次搜索")).toBeTruthy();
  });
});
