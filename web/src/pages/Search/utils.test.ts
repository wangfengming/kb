import { describe, expect, it } from "@jest/globals";

import type { SearchHit } from "@/api/types";

import { excerpt, groupHits, highlightSegments } from "./utils";

function hit(chunkId: number, docId: string, docName: string): SearchHit {
  return {
    chunk_id: chunkId,
    doc_id: docId,
    doc_name: docName,
    page: 1,
    heading_path: null,
    text: "正文",
    score: 0.1,
    similarity: 0.6,
  };
}

describe("Search utils", () => {
  it("同一文档的多个命中段合并成一组，不同文档保持首次出现顺序", () => {
    const groups = groupHits([hit(1, "doc-a", "甲.pdf"), hit(2, "doc-b", "乙.pdf"), hit(3, "doc-a", "甲.pdf")]);

    expect(groups.map((group) => group.doc_id)).toEqual(["doc-a", "doc-b"]);
    expect(groups[0].hits.map((item) => item.chunk_id)).toEqual([1, 3]);
    expect(groups[1].hits.map((item) => item.chunk_id)).toEqual([2]);
  });

  it("中文查询词在正文中分段高亮，片段拼回原文", () => {
    const text = "员工出差住宿标准按城市分级执行。";
    const segments = highlightSegments(text, ["住宿", "标准"]);

    expect(segments.filter((segment) => segment.isMatch).map((segment) => segment.text)).toEqual(["住宿", "标准"]);
    expect(segments.map((segment) => segment.text).join("")).toBe(text);
  });

  it("英文高亮忽略大小写，长词优先不重复切分", () => {
    const segments = highlightSegments("Quarterly Revenue report", ["revenue", "Quarterly"]);

    expect(segments.filter((segment) => segment.isMatch).map((segment) => segment.text)).toEqual([
      "Quarterly",
      "Revenue",
    ]);
  });

  it("没有可用查询词时原样返回，不产生空片段", () => {
    expect(highlightSegments("正文", ["  "])).toEqual([{ text: "正文", isMatch: false, start: 0 }]);
  });

  it("摘要从首个命中词前截取，并标出省略号", () => {
    const text = `${`前文`.repeat(40)}住宿标准${`后文`.repeat(200)}`;
    const snippet = excerpt(text, ["住宿标准"], 40);

    expect(snippet.startsWith("…")).toBe(true);
    expect(snippet).toContain("住宿标准");
    expect(snippet.endsWith("…")).toBe(true);
  });

  it("正文短且命中在开头时直接返回全文", () => {
    expect(excerpt("住宿标准", ["住宿"], 100)).toBe("住宿标准");
  });

  it("摘要去掉切片首行的文档名与标题路径", () => {
    expect(excerpt("《差旅制度》 > 住宿 > 标准\n员工住宿标准按城市分级。", ["住宿"])).toBe("员工住宿标准按城市分级。");
  });
});
