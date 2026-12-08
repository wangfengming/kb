import type { Chunk, Doc } from "@/api/types";

export const STATUS_TEXT: Record<Doc["status"], string> = {
  pending: "排队中",
  parsing: "解析中",
  chunking: "分块中",
  embedding: "向量化",
  ready: "已就绪",
  failed: "失败",
};

export type StatusTone = "processing" | "ready" | "failed";

export function statusTone(doc: Doc): StatusTone {
  if (doc.status === "ready") return "ready";
  if (doc.status === "failed") return "failed";
  return "processing";
}

export function statusText(doc: Doc): string {
  return doc.status === "failed" ? "失败" : STATUS_TEXT[doc.status];
}

/** 名称下方的次级信息：只放用户会用来核对的信息 */
export function documentSubline(doc: Doc): string {
  if (doc.status === "failed") return doc.error ?? "解析失败";
  const parts: string[] = [];
  if (doc.page_count) parts.push(`${doc.page_count} 页`);
  if (doc.ocr_pages > 0) parts.push(`其中 ${doc.ocr_pages} 页走了 OCR`);
  parts.push(formatDate(doc.created_at));
  return parts.join("，");
}

export function formatDate(value: string): string {
  return new Date(value).toLocaleDateString("zh-CN");
}

export function formatDateTime(value: string): string {
  return new Date(value).toLocaleString("zh-CN", { hour12: false });
}

// ---------------------------------------------------------------- 正文重组

export interface DocBlock {
  kind: "prose" | "table";
  text: string;
}

export interface DocSection {
  path: string;
  page: number | null;
  pageEnd: number | null;
  ocr: boolean;
  blocks: DocBlock[];
}

const MAX_OVERLAP = 200;

/** 正文按线性顺序阅读，标题只留最后一级；完整路径放到 title 里备查 */
export function shortHeading(path: string): string {
  const parts = path.split(">");
  return parts[parts.length - 1].trim();
}

/**
 * 把切片还原成可读正文。
 *
 * 切片是为检索切的：每块都带标题前缀、相邻块有 10% 重叠、长表每段重复表头。
 * 直接平铺会把同一段话印两遍，所以按标题分组、去掉重叠、合并重复表头。
 */
export function groupChunks(chunks: Chunk[]): DocSection[] {
  const sections: DocSection[] = [];
  for (const chunk of chunks) {
    const path = chunk.heading_path ?? "";
    const body = chunkBody(chunk.text);
    if (!body) continue;

    let section = sections[sections.length - 1];
    if (!section || section.path !== path) {
      section = { path, page: chunk.page, pageEnd: chunk.page, ocr: chunk.ocr, blocks: [] };
      sections.push(section);
    }
    if (chunk.page) section.pageEnd = chunk.page;
    section.ocr = section.ocr || chunk.ocr;
    appendBlock(section.blocks, body);
  }
  return sections;
}

/** 切片正文首行是「《文档名》 > 标题路径」，展示时由分组标题代替 */
function chunkBody(text: string): string {
  const newline = text.indexOf("\n");
  if (newline >= 0 && text.startsWith("《")) return text.slice(newline + 1).trim();
  return text.trim();
}

function appendBlock(blocks: DocBlock[], body: string): void {
  const kind: DocBlock["kind"] = body.startsWith("|") ? "table" : "prose";
  const last = blocks[blocks.length - 1];
  if (!last || last.kind !== kind) {
    blocks.push({ kind, text: body });
    return;
  }
  if (kind === "table") {
    last.text = mergeTable(last.text, body);
    return;
  }
  last.text = mergeProse(last.text, body);
}

function mergeProse(previous: string, next: string): string {
  return previous + next.slice(overlapLength(previous, next));
}

/** 相邻正文块的重叠长度：从最长往短试，找不到就当成新段落 */
function overlapLength(previous: string, next: string): number {
  const limit = Math.min(MAX_OVERLAP, previous.length, next.length);
  for (let size = limit; size > 0; size -= 1) {
    if (previous.endsWith(next.slice(0, size))) return size;
  }
  return 0;
}

/** 长表按行切时会重复表头，合并时去掉后续块的表头 */
function mergeTable(previous: string, next: string): string {
  const previousLines = previous.split("\n");
  const nextLines = next.split("\n");
  const header = previousLines.slice(0, 2);
  const repeated = nextLines.length > 2 && header.every((line, index) => line === nextLines[index]);
  const rows = repeated ? nextLines.slice(2) : nextLines;
  return previous + "\n" + rows.join("\n");
}

