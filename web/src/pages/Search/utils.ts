import type { SearchHit } from "@/api/types";

const EXCERPT_CHARS = 260;
/** 命中词前保留的上下文，避免摘要从词中间开始 */
const CONTEXT_CHARS = 40;

export interface TextSegment {
  text: string;
  isMatch: boolean;
  /** 片段在原文中的起点，用作列表 key */
  start: number;
}

export interface SearchGroup {
  doc_id: string;
  doc_name: string;
  /** 同一文档的命中段，保持召回顺序 */
  hits: SearchHit[];
}

/** 结果页以文档为单位展示：同一文档的多个命中段合并成一组 */
export function groupHits(hits: SearchHit[]): SearchGroup[] {
  const groups = new Map<string, SearchGroup>();
  for (const hit of hits) {
    const group = groups.get(hit.doc_id);
    if (group) {
      group.hits.push(hit);
    } else {
      groups.set(hit.doc_id, { doc_id: hit.doc_id, doc_name: hit.doc_name, hits: [hit] });
    }
  }
  return [...groups.values()];
}

function escapeRegExp(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

/** 长词优先，避免「住宿标准」被拆成「住宿」「标准」两个高亮 */
function buildPattern(terms: string[]): RegExp | null {
  const unique = new Map<string, string>();
  for (const term of terms) {
    const trimmed = term.trim();
    if (trimmed) unique.set(trimmed.toLowerCase(), trimmed);
  }
  if (unique.size === 0) return null;
  const alternatives = [...unique.values()].sort((a, b) => b.length - a.length).map(escapeRegExp);
  return new RegExp(alternatives.join("|"), "gi");
}

export function highlightSegments(text: string, terms: string[]): TextSegment[] {
  const pattern = buildPattern(terms);
  if (!pattern) return [{ text, isMatch: false, start: 0 }];

  const segments: TextSegment[] = [];
  let cursor = 0;
  for (const match of text.matchAll(pattern)) {
    const start = match.index;
    if (start === undefined) continue;
    if (start > cursor) segments.push({ text: text.slice(cursor, start), isMatch: false, start: cursor });
    segments.push({ text: match[0], isMatch: true, start });
    cursor = start + match[0].length;
  }
  if (cursor < text.length) {
    segments.push({ text: text.slice(cursor), isMatch: false, start: cursor });
  }
  return segments.length ? segments : [{ text, isMatch: false, start: 0 }];
}

/** 切片首行是「《文档名》 > 标题路径」，结果卡已单独展示文档名，摘要不重复它 */
function stripChunkPrefix(text: string): string {
  const newline = text.indexOf("\n");
  if (newline >= 0 && text.startsWith("《")) return text.slice(newline + 1).trim();
  return text.trim();
}

/** 从首个命中词附近截取摘要；没有命中词就从头截 */
export function excerpt(text: string, terms: string[], maxChars = EXCERPT_CHARS): string {
  const body = stripChunkPrefix(text);
  const pattern = buildPattern(terms);
  const first = pattern?.exec(body);
  const matchIndex = first?.index ?? 0;
  const matchEnd = first ? matchIndex + first[0].length : 0;
  const start = Math.max(0, matchIndex - CONTEXT_CHARS);
  if (start === 0 && body.length <= maxChars) return body;
  const end = Math.min(body.length, Math.max(start + maxChars, matchEnd));
  return `${start > 0 ? "…" : ""}${body.slice(start, end)}${end < body.length ? "…" : ""}`;
}
