import type { ChatMeta, MessageRow, TracePayload } from "@/api/types";

import type { Message } from "./store";

const DAY = 24 * 60 * 60 * 1000;

/**
 * 用户是否正在选中文本。
 *
 * 流式回答会把滚动条不断拉到底部，选区会跟着内容一起移动甚至被丢弃；
 * 选中期间一律不抢滚动，等用户自己决定什么时候回到底部。
 */
export function hasTextSelection(): boolean {
  const selection = window.getSelection();
  return selection !== null && !selection.isCollapsed;
}

/** 历史消息行 → 视图消息；stopped 只有在用户中断过的那一轮才为 true */
export function toMessage(row: MessageRow): Message {
  return {
    id: String(row.id),
    role: row.role,
    content: row.content,
    sources: Array.isArray(row.sources) ? row.sources : [],
    steps: row.trace?.steps ?? [],
    stopped: row.stopped || undefined,
    createdAt: row.created_at,
  };
}

/** 流式元信息拼一条助手消息；stopped 表示这一轮被用户停止 */
export function toAssistantMessage(
  content: string,
  meta: ChatMeta | null,
  trace: TracePayload | null,
  stopped = false,
): Message {
  return {
    id: crypto.randomUUID(),
    role: "assistant",
    content,
    sources: meta?.sources ?? [],
    steps: trace?.steps ?? [],
    stopped: stopped || undefined,
    createdAt: new Date().toISOString(),
  };
}

/** 最后一条提问的下标；没有提问时返回 -1 */
export function lastUserIndex<T extends Pick<Message, "role">>(messages: readonly T[]): number {
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    if (messages[index].role === "user") return index;
  }
  return -1;
}

/** 只有拿到库 id 的提问才能编辑重发；乐观插入的本地记录在服务端还不存在 */
export function isPersistedId(messageId: string): boolean {
  return /^\d+$/.test(messageId);
}

/** 高亮切片：hit=true 的部分交给调用方渲染成 mark */
export interface HighlightPart {
  text: string;
  hit: boolean;
}

/** 与后端 ES highlight 约定的标记字符：正文里不会出现，成对出现时才算命中 */
const HIT_OPEN = "\u0001";
const HIT_CLOSE = "\u0002";

/** 标题高亮用的检索词：按空白切分并去重 */
export function searchTerms(keyword: string): string[] {
  return [...new Set(keyword.trim().split(/\s+/).filter(Boolean))];
}

/**
 * 按检索词切标题；大小写不敏感，长词优先，避免短词把长词切碎。
 * 只做字面匹配：ES 靠分词命中而字面不重合时不标——宁可不标，也不标错位置。
 */
export function splitByTerms(text: string, terms: string[]): HighlightPart[] {
  const usable = terms.filter(Boolean).sort((a, b) => b.length - a.length);
  if (usable.length === 0) return [{ text, hit: false }];
  const pattern = new RegExp(`(${usable.map(escapeRegExp).join("|")})`, "gi");
  const lowered = usable.map((term) => term.toLowerCase());
  return text
    .split(pattern)
    .filter((part) => part !== "")
    .map((part) => ({ text: part, hit: lowered.includes(part.toLowerCase()) }));
}

/** 切后端用 ES highlight 标好的片段；落单的标记字符当普通文本，不显示出来 */
export function splitByMarks(text: string): HighlightPart[] {
  const parts: HighlightPart[] = [];
  let rest = text;
  while (rest) {
    const open = rest.indexOf(HIT_OPEN);
    const close = open < 0 ? -1 : rest.indexOf(HIT_CLOSE, open + 1);
    if (open < 0 || close < 0) {
      parts.push({ text: stripMarks(rest), hit: false });
      break;
    }
    if (open > 0) parts.push({ text: stripMarks(rest.slice(0, open)), hit: false });
    parts.push({ text: rest.slice(open + 1, close), hit: true });
    rest = rest.slice(close + 1);
  }
  return parts.filter((part) => part.text !== "");
}

function stripMarks(text: string): string {
  return text.split(HIT_OPEN).join("").split(HIT_CLOSE).join("");
}

function escapeRegExp(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

export interface ConversationGroup<T> {
  label: string;
  items: T[];
}

/** 会话按最近活动分组：今天 / 7 天内 / 30 天内 / 更早 */
export function groupByTime<T extends { last_active_at: string }>(items: T[]): ConversationGroup<T>[] {
  const now = Date.now();
  const buckets: ConversationGroup<T>[] = [
    { label: "今天", items: [] },
    { label: "7 天内", items: [] },
    { label: "30 天内", items: [] },
    { label: "更早", items: [] },
  ];

  for (const item of items) {
    const age = now - new Date(item.last_active_at).getTime();
    if (age < DAY) buckets[0].items.push(item);
    else if (age < 7 * DAY) buckets[1].items.push(item);
    else if (age < 30 * DAY) buckets[2].items.push(item);
    else buckets[3].items.push(item);
  }
  return buckets.filter((bucket) => bucket.items.length > 0);
}
