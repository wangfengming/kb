import { render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, jest } from "@jest/globals";
import { MemoryRouter, Route, Routes } from "react-router-dom";

import type { SearchHit } from "@/api/types";

import { SearchScreen } from "./Screen";
import * as store from "./store";

jest.mock("./store", () => ({
  useSearch: jest.fn(),
  ensureSearch: jest.fn(),
  runSearch: jest.fn(),
  rememberScroll: jest.fn(),
  readScrollTop: jest.fn(() => 0),
}));

const storeMock = jest.mocked(store);

const hit: SearchHit = {
  chunk_id: 7,
  doc_id: "doc-1",
  doc_name: "差旅制度.pdf",
  page: 3,
  heading_path: "住宿 > 标准",
  text: "员工出差住宿标准按城市分级执行。",
  score: 0.02,
  similarity: 0.83,
};

const secondHit: SearchHit = {
  ...hit,
  chunk_id: 8,
  page: 4,
  heading_path: "审批记录",
  text: "审批记录与知会记录。",
  similarity: 0.61,
};

function renderPage(path: string): void {
  render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="/search" element={<SearchScreen />} />
      </Routes>
    </MemoryRouter>,
  );
}

describe("SearchScreen", () => {
  beforeEach(() => {
    jest.clearAllMocks();
  });

  it("从地址里的 q 恢复检索，命中词高亮且整行链到文档详情", () => {
    storeMock.useSearch.mockReturnValue({
      query: "住宿标准",
      terms: ["住宿", "标准"],
      hits: [hit, secondHit],
      summary: "命中 2 段（本地融合）",
      reranked: false,
      error: null,
      isLoading: false,
      hasSearched: true,
    });

    renderPage("/search?q=%E4%BD%8F%E5%AE%BF%E6%A0%87%E5%87%86");

    expect(storeMock.ensureSearch).toHaveBeenCalledWith("住宿标准");
    expect(screen.getByText("差旅制度.pdf")).toBeTruthy();
    expect(screen.getByText("1 篇")).toBeTruthy();
    expect(screen.getByText("2 段命中")).toBeTruthy();
    expect(screen.getByText("住宿")).toBeTruthy();
    expect(screen.getByText("标准")).toBeTruthy();
    const links = screen.getAllByRole("link", { name: "打开 差旅制度.pdf" });
    expect(links).toHaveLength(1);
    expect(links[0].getAttribute("href")).toBe("/documents/doc-1");
  });

  it("没有 q 时只给输入提示，不触发检索", () => {
    storeMock.useSearch.mockReturnValue({
      query: "",
      terms: [],
      hits: [],
      summary: "",
      reranked: false,
      error: null,
      isLoading: false,
      hasSearched: false,
    });

    renderPage("/search");

    expect(storeMock.ensureSearch).not.toHaveBeenCalled();
    expect(screen.getByText("输入关键词开始检索。")).toBeTruthy();
  });

  it("rerank 生效时展示重排分，不再拿余弦相似度充当排序依据", () => {
    storeMock.useSearch.mockReturnValue({
      query: "住宿标准",
      terms: ["住宿", "标准"],
      hits: [{ ...hit, score: 0.912 }],
      summary: "命中 1 段（rerank）",
      reranked: true,
      error: null,
      isLoading: false,
      hasSearched: true,
    });

    renderPage("/search?q=%E4%BD%8F%E5%AE%BF%E6%A0%87%E5%87%86");

    expect(screen.getByText("重排分 0.912")).toBeTruthy();
    expect(screen.queryByText(/相似度/)).toBeNull();
  });
});
