import { describe, expect, it } from "@jest/globals";

import type { Chunk, Doc } from "@/api/types";

import { documentSubline, groupChunks, shortHeading, statusText, statusTone } from "./utils";

function doc(overrides: Partial<Doc>): Doc {
  return {
    id: "doc-1",
    name: "手册.pdf",
    mime: "application/pdf",
    size_bytes: 1024,
    status: "ready",
    progress: 100,
    error: null,
    page_count: null,
    ocr_pages: 0,
    embedding_model: "bge-m3",
    embedding_dim: 1024,
    created_at: "2026-12-10T10:00:00Z",
    updated_at: "2026-12-10T10:00:00Z",
    ...overrides,
  };
}

function chunk(text: string, headingPath: string, page: number | null = 1): Chunk {
  return { ord: 1, page, heading_path: headingPath, text, ocr: false };
}

describe("Documents utils", () => {
  it("状态映射为语义色调，失败态文案保留", () => {
    expect(statusTone(doc({ status: "ready" }))).toBe("ready");
    expect(statusTone(doc({ status: "failed" }))).toBe("failed");
    expect(statusTone(doc({ status: "parsing" }))).toBe("processing");
    expect(statusText(doc({ status: "parsing" }))).toBe("解析中");
    expect(statusText(doc({ status: "failed" }))).toBe("失败");
  });

  it("失败文档的次级信息优先展示错误原因", () => {
    expect(documentSubline(doc({ status: "failed", error: "OCR 超时" }))).toBe("OCR 超时");
    expect(documentSubline(doc({ status: "failed", error: null }))).toBe("解析失败");
  });

  it("成功文档的次级信息带页数、OCR 与创建日期", () => {
    const subline = documentSubline(doc({ page_count: 3, ocr_pages: 2 }));
    expect(subline).toContain("3 页");
    expect(subline).toContain("其中 2 页走了 OCR");
  });

  it("切片正文去掉文档名首行，相邻切片按重叠去重", () => {
    const sections = groupChunks([chunk("《手册》 > 概述\nABCDE", "概述"), chunk("《手册》 > 概述\nCDEFG", "概述")]);

    expect(sections).toHaveLength(1);
    expect(sections[0].blocks).toEqual([{ kind: "prose", text: "ABCDEFG" }]);
  });

  it("不同标题拆成新分组，展示时只保留最后一级标题", () => {
    const sections = groupChunks([chunk("正文一", "产品 > 安装"), chunk("正文二", "产品 > 卸载")]);

    expect(sections.map((section) => section.path)).toEqual(["产品 > 安装", "产品 > 卸载"]);
    expect(shortHeading("产品 > 安装")).toBe("安装");
  });

  it("长表分段重复的表头在合并时去掉", () => {
    const sections = groupChunks([
      chunk("|列A|列B|\n|---|---|\n|1|2|", "表格"),
      chunk("|列A|列B|\n|---|---|\n|3|4|", "表格"),
    ]);

    expect(sections[0].blocks).toEqual([{ kind: "table", text: "|列A|列B|\n|---|---|\n|1|2|\n|3|4|" }]);
  });
});
