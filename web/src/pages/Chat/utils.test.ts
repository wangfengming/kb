import { afterEach, beforeEach, describe, expect, it, jest } from "@jest/globals";

import { groupByTime } from "./utils";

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
