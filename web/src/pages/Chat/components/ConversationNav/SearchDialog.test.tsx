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
  };
}

function renderDialog(): ReturnType<typeof render> {
  return render(
    <MemoryRouter>
      <SearchDialog onClose={jest.fn()} />
    </MemoryRouter>,
  );
}

describe("SearchDialog", () => {
  beforeEach(() => {
    jest.useFakeTimers();
    localStorage.clear();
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

    expect(searchMock).toHaveBeenCalledWith("知识库", "title");
    expect(screen.getByRole("button", { name: /知识库/ })).toBeTruthy();

    fireEvent.change(screen.getByPlaceholderText("搜索会话"), { target: { value: " " } });

    expect(screen.queryByRole("button", { name: /知识库/ })).toBeNull();
    expect(screen.getByText("输入关键词，搜索会话标题。")).toBeTruthy();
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

    expect(searchMock).toHaveBeenNthCalledWith(1, "第一次", "title");
    expect(searchMock).toHaveBeenNthCalledWith(2, "第二次", "title");
    expect(screen.getByRole("button", { name: /第二次/ })).toBeTruthy();
  });

  it("切换搜索范围立即用当前关键词重查，并高亮命中片段", async () => {
    searchMock.mockResolvedValue([{ ...row("1", "排障记录"), snippet: "导出报表报了 \u0001137\u0002 退出码" }]);
    renderDialog();

    fireEvent.change(screen.getByPlaceholderText("搜索会话"), { target: { value: "退出码" } });
    await act(async () => {
      jest.advanceTimersByTime(200);
      await Promise.resolve();
    });
    expect(searchMock).toHaveBeenLastCalledWith("退出码", "title");

    const contentOption = screen.getByRole("radio", { name: "含内容" });
    fireEvent.click(contentOption);
    await act(async () => {
      jest.advanceTimersByTime(200);
      await Promise.resolve();
    });

    expect(contentOption.getAttribute("aria-checked")).toBe("true");
    expect(searchMock).toHaveBeenLastCalledWith("退出码", "title_and_content");
    expect(screen.getByText("137").tagName).toBe("MARK");
  });

  it("标题里的检索词也高亮", async () => {
    searchMock.mockResolvedValue([row("1", "北京住宿上限与报销时限")]);
    renderDialog();

    fireEvent.change(screen.getByPlaceholderText("搜索会话"), { target: { value: "住宿" } });
    await act(async () => {
      jest.advanceTimersByTime(200);
      await Promise.resolve();
    });

    expect(screen.getByText("住宿").tagName).toBe("MARK");
    expect(screen.getByText("北京").textContent).toBe("北京");
  });

  it("搜索范围持久化到 localStorage，重新打开沿用上次选择", () => {
    const first = renderDialog();
    fireEvent.click(screen.getByRole("radio", { name: "含内容" }));

    expect(localStorage.getItem("kb.chat.searchScope")).toBe("title_and_content");

    first.unmount();
    renderDialog();

    expect(screen.getByRole("radio", { name: "含内容" }).getAttribute("aria-checked")).toBe("true");
    expect(screen.getByText("输入关键词，同时搜索标题与对话内容。")).toBeTruthy();
  });

  it("关键词为空时切换范围只改提示，不发请求", () => {
    renderDialog();

    expect(screen.getByText("输入关键词，搜索会话标题。")).toBeTruthy();
    fireEvent.click(screen.getByRole("radio", { name: "含内容" }));

    expect(screen.getByText("输入关键词，同时搜索标题与对话内容。")).toBeTruthy();
    expect(searchMock).not.toHaveBeenCalled();
  });

  it("回车不再打开选中项，只有点击才进入会话", async () => {
    const onClose = jest.fn();
    searchMock.mockResolvedValue([row("1", "知识库会话")]);
    render(
      <MemoryRouter>
        <SearchDialog onClose={onClose} />
      </MemoryRouter>,
    );

    fireEvent.change(screen.getByPlaceholderText("搜索会话"), { target: { value: "知识库" } });
    await act(async () => {
      jest.advanceTimersByTime(200);
      await Promise.resolve();
    });

    fireEvent.keyDown(screen.getByPlaceholderText("搜索会话"), { key: "Enter" });

    expect(onClose).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: /知识库/ }));

    expect(onClose).toHaveBeenCalled();
  });

  it("切换范围后旧结果立即作废，不拿旧片段充数", async () => {
    searchMock.mockResolvedValue([{ ...row("1", "排障记录"), snippet: "旧片段" }]);
    renderDialog();

    fireEvent.change(screen.getByPlaceholderText("搜索会话"), { target: { value: "退出码" } });
    await act(async () => {
      jest.advanceTimersByTime(200);
      await Promise.resolve();
    });
    expect(screen.getByText("旧片段")).toBeTruthy();

    fireEvent.click(screen.getByRole("radio", { name: "含内容" }));

    // 定时器还没跑，旧结果就必须已经消失：显示「正在搜索…」而不是旧片段
    expect(screen.queryByText("旧片段")).toBeNull();
    expect(screen.getByText("正在搜索…")).toBeTruthy();
  });
});
