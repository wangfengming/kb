import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "@jest/globals";
import { MemoryRouter } from "react-router-dom";

import type { Source } from "@/api/types";

import { SourceCard } from "./SourceCard";

function renderCard(source: Source): void {
  render(
    <MemoryRouter initialEntries={["/chat/conv-1"]}>
      <ol>
        <SourceCard source={source} />
      </ol>
    </MemoryRouter>,
  );
}

describe("SourceCard", () => {
  it("文档引用整块可点，进入文档详情页", () => {
    renderCard({
      index: 1,
      source_type: "document",
      doc_id: "doc-1",
      doc_name: "制度.pdf",
      snippet: "正文",
    });

    const link = screen.getByRole("link", { name: "打开 制度.pdf" });
    expect(link.getAttribute("href")).toBe("/documents/doc-1");
  });

  it("网页引用只保留原始网址，不链到文档详情", () => {
    renderCard({
      index: 2,
      source_type: "web",
      title: "标题",
      url: "https://example.com",
      snippet: "摘要",
    });

    expect(screen.queryByRole("link", { name: /打开/ })).toBeNull();
    expect(screen.getByText("https://example.com").getAttribute("href")).toBe("https://example.com");
  });
});
