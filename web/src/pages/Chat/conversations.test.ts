import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it } from "@jest/globals";

import { applyTitle, upsertConversation, useConversations } from "./conversations";

describe("会话标题回填", () => {
  afterEach(cleanup);

  it("新建会话先显示占位词，起名回来只改标题", () => {
    act(() => {
      upsertConversation("apply-a");
      upsertConversation("apply-b");
    });
    const { result } = renderHook(() => useConversations());
    const order = result.current.items.map((item) => item.id);
    expect(result.current.items.find((item) => item.id === "apply-a")?.title).toBe("新会话");

    act(() => applyTitle("apply-a", "差旅报销标准"));

    expect(result.current.items.map((item) => item.id)).toEqual(order);
    expect(result.current.items.find((item) => item.id === "apply-a")?.title).toBe("差旅报销标准");
  });

  it("未知 id 或标题没变时不换快照", () => {
    act(() => upsertConversation("apply-c"));
    const { result } = renderHook(() => useConversations());
    const snapshot = result.current.items;

    act(() => applyTitle("apply-missing", "新标题"));
    act(() => applyTitle("apply-c", "新会话"));

    expect(result.current.items).toBe(snapshot);
  });
});
