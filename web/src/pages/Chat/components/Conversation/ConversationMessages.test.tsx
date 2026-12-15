import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it } from "@jest/globals";
import { MemoryRouter } from "react-router-dom";

import type { Message } from "../../types";

import { ConversationMessages } from "./ConversationMessages";

const messages: Message[] = [
  {
    id: "m-1",
    role: "assistant",
    content: "甲回答",
    sources: [{ index: 1, source_type: "document", doc_id: "doc-1", doc_name: "甲.pdf", snippet: "甲正文" }],
  },
  {
    id: "m-2",
    role: "assistant",
    content: "乙回答",
    sources: [{ index: 1, source_type: "document", doc_id: "doc-2", doc_name: "乙.pdf", snippet: "乙正文" }],
  },
];

function renderMessages(): void {
  render(
    <MemoryRouter>
      <ConversationMessages messages={messages} scrollRef={{ current: null }} isEmpty={false}>
        {(showSources) => (
          <>
            <button onClick={() => showSources("m-1")}>看甲引用</button>
            <button onClick={() => showSources("m-2")}>看乙引用</button>
          </>
        )}
      </ConversationMessages>
    </MemoryRouter>,
  );
}

describe("ConversationMessages", () => {
  it("切换消息的引用面板时，上一条消息的展开状态不残留", () => {
    renderMessages();

    fireEvent.click(screen.getByText("看甲引用"));
    const firstBody = screen.getByRole("button", { name: "甲正文" });
    fireEvent.click(firstBody);
    expect(firstBody.getAttribute("aria-expanded")).toBe("true");

    fireEvent.click(screen.getByText("看乙引用"));
    expect(screen.queryByText("甲正文")).toBeNull();
    expect(screen.getByRole("button", { name: "乙正文" }).getAttribute("aria-expanded")).toBe("false");
  });
});
