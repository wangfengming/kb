import { fireEvent, render, screen } from "@testing-library/react";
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
  it("文档引用只有标题可跳转，进入文档详情页", () => {
    renderCard({
      index: 1,
      source_type: "document",
      doc_id: "doc-1",
      doc_name: "制度.pdf",
      snippet: "完整切片正文",
    });

    const link = screen.getByRole("link", { name: "打开 制度.pdf" });
    expect(link.getAttribute("href")).toBe("/documents/doc-1");
    expect(screen.getByText("完整切片正文").closest("a")).toBeNull();
  });

  it("正文是展开按钮，点击切换完整切片，不触发跳转", () => {
    renderCard({
      index: 1,
      source_type: "document",
      doc_id: "doc-1",
      doc_name: "制度.pdf",
      snippet: "完整切片正文",
    });

    const body = screen.getByRole("button", { name: "完整切片正文" });
    expect(body.getAttribute("aria-expanded")).toBe("false");
    fireEvent.click(body);
    expect(body.getAttribute("aria-expanded")).toBe("true");
    fireEvent.click(body);
    expect(body.getAttribute("aria-expanded")).toBe("false");
  });

  it("网页引用标题打开原站，网址是纯文本", () => {
    renderCard({
      index: 2,
      source_type: "web",
      title: "标题",
      url: "https://example.com",
      snippet: "摘要",
    });

    expect(screen.queryByRole("link", { name: /打开/ })).toBeNull();
    expect(screen.getByRole("link", { name: "标题" }).getAttribute("href")).toBe("https://example.com");
    expect(screen.getByText("https://example.com").closest("a")).toBeNull();
  });
});
