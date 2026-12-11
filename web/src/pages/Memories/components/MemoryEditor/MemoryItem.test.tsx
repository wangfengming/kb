import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "@jest/globals";
import { MemoryRouter } from "react-router-dom";

import type { MemoryRow } from "@/api/types";

import { MemoryItem } from "./MemoryItem";

function memory(overrides: Partial<MemoryRow>): MemoryRow {
  return {
    id: "memory-1",
    kind: "preference",
    content: "回答先给结论",
    origin: "manual",
    is_pinned: false,
    use_count: 0,
    source_conversation_id: null,
    last_used_at: null,
    created_at: "2026-12-11T10:00:00Z",
    updated_at: "2026-12-11T10:00:00Z",
    ...overrides,
  };
}

describe("MemoryItem", () => {
  it("手动维护的记忆展示来源标识，不出现来源会话链接", () => {
    render(
      <MemoryRouter>
        <MemoryItem memory={memory({ origin: "manual" })} />
      </MemoryRouter>,
    );

    expect(screen.getByText("手动维护")).toBeTruthy();
    expect(screen.queryByText("来源会话")).toBeNull();
  });

  it("对话抽取的记忆展示来源标识，并保留来源会话链接", () => {
    render(
      <MemoryRouter>
        <MemoryItem memory={memory({ origin: "extracted", source_conversation_id: "conv-1" })} />
      </MemoryRouter>,
    );

    expect(screen.getByText("自动提取")).toBeTruthy();
    expect(screen.getByText("来源会话")).toBeTruthy();
  });
});
