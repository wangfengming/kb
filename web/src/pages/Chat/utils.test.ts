import { afterEach, beforeEach, describe, expect, it, jest } from "@jest/globals";

import type { Message } from "./store";
import { groupByTime, isPersistedId, lastUserIndex, toMessage } from "./utils";

function item(id: string, last_active_at: string): { id: string; last_active_at: string } {
  return { id, last_active_at };
}

describe("Chat utils", () => {
  beforeEach(() => {
    jest.useFakeTimers();
    jest.setSystemTime(new Date("2026-12-10T12:00:00Z"));
  });

  afterEach(() => {
    jest.useRealTimers();
  });

  it("会话按最近活动分到今天 / 7 天内 / 30 天内 / 更早", () => {
    const groups = groupByTime([
      item("today", "2026-12-10T11:00:00Z"),
      item("week", "2026-12-08T00:00:00Z"),
      item("month", "2026-12-01T00:00:00Z"),
      item("older", "2026-10-01T00:00:00Z"),
    ]);

    expect(groups.map((group) => group.label)).toEqual(["今天", "7 天内", "30 天内", "更早"]);
    expect(groups.map((group) => group.items.map((entry) => entry.id))).toEqual([
      ["today"],
      ["week"],
      ["month"],
      ["older"],
    ]);
  });

  it("空分组不出现", () => {
    const groups = groupByTime([item("older", "2026-10-01T00:00:00Z")]);
    expect(groups).toHaveLength(1);
    expect(groups[0].label).toBe("更早");
  });
});

describe("消息映射", () => {
  it("isPersistedId 只认库里的数字 id", () => {
    expect(isPersistedId("42")).toBe(true);
    expect(isPersistedId("0f8c-2b1e")).toBe(false);
  });

  it("lastUserIndex 取最后一条提问，没有提问返回 -1", () => {
    const messages: Message[] = [
      { id: "1", role: "user", content: "a" },
      { id: "2", role: "assistant", content: "b" },
      { id: "3", role: "user", content: "c" },
    ];
    expect(lastUserIndex(messages)).toBe(2);
    expect(lastUserIndex([{ id: "1", role: "assistant", content: "a" }])).toBe(-1);
  });

  it("toMessage 带上 stopped 与 created_at", () => {
    const message = toMessage({
      id: 7,
      role: "assistant",
      content: "半截",
      route: "kb",
      sources: null,
      trace: null,
      created_at: "2026-12-10T10:00:00Z",
      stopped: true,
    });
    expect(message.id).toBe("7");
    expect(message.sources).toEqual([]);
    expect(message.stopped).toBe(true);
    expect(message.createdAt).toBe("2026-12-10T10:00:00Z");
  });
});
