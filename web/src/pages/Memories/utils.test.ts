import { describe, expect, it } from "@jest/globals";

import type { MemoryRow } from "@/api/types";

import { formatMoment, groupMemories, messageOf, sortMemories } from "./utils";

function memory(overrides: Partial<MemoryRow>): MemoryRow {
  return {
    id: "memory-1",
    kind: "preference",
    content: "回答要简洁",
    origin: "manual",
    is_pinned: false,
    use_count: 1,
    source_conversation_id: null,
    last_used_at: null,
    created_at: "2026-12-09T10:00:00Z",
    updated_at: "2026-12-09T10:00:00Z",
    ...overrides,
  };
}

describe("Memories utils", () => {
  it("排序：置顶优先，同级按最近使用时间倒序", () => {
    const sorted = sortMemories([
      memory({ id: "new", last_used_at: "2026-12-10T10:00:00Z" }),
      memory({ id: "pinned-old", is_pinned: true, last_used_at: "2026-11-01T10:00:00Z" }),
      memory({ id: "pinned-new", is_pinned: true, last_used_at: "2026-12-09T10:00:00Z" }),
    ]);

    expect(sorted.map((item) => item.id)).toEqual(["pinned-new", "pinned-old", "new"]);
  });

  it("未使用过的记忆按创建时间兜底排序", () => {
    const sorted = sortMemories([
      memory({ id: "older", last_used_at: null, created_at: "2026-11-01T10:00:00Z" }),
      memory({ id: "newer", last_used_at: null, created_at: "2026-12-01T10:00:00Z" }),
    ]);

    expect(sorted.map((item) => item.id)).toEqual(["newer", "older"]);
  });

  it("分组按固定类型顺序输出，空分组被过滤", () => {
    const groups = groupMemories([
      memory({ kind: "context", id: "context-1" }),
      memory({ kind: "profile", id: "profile-1" }),
    ]);

    expect(groups.map((group) => group.kind)).toEqual(["profile", "context"]);
    expect(groups.map((group) => group.items.map((item) => item.id))).toEqual([["profile-1"], ["context-1"]]);
  });

  it("今年不显示年份，往年显示年份，非法时间返回空串", () => {
    const thisYear = new Date().getFullYear();
    expect(formatMoment(`${thisYear}-01-05T00:00:00Z`)).not.toContain(String(thisYear));
    expect(formatMoment("2020-01-05T00:00:00Z")).toContain("2020");
    expect(formatMoment("not-a-date")).toBe("");
  });

  it("错误信息优先取 Error 内容，其余兜底为操作失败", () => {
    expect(messageOf(new Error("内容不能为空"))).toBe("内容不能为空");
    expect(messageOf("字符串")).toBe("操作失败");
  });
});
