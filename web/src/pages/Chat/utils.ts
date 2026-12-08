export const ROUTE_LABEL: Record<"kb" | "web" | "chat", string> = {
  kb: "检索知识库",
  web: "联网搜索",
  chat: "直接回答",
};

export const WEB_MODE_LABEL: Record<"off" | "auto" | "force", string> = {
  off: "不联网",
  auto: "自动联网",
  force: "强制联网",
};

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

export interface ConversationGroup<T> {
  label: string;
  items: T[];
}

/** 会话按最近活动分组：今天 / 7 天内 / 30 天内 / 更早 */
export function groupByTime<T extends { last_active_at: string }>(
  items: T[],
): ConversationGroup<T>[] {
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

