import type { MemoryKind, MemoryOrigin, MemoryRow } from "@/api/types";

export const KIND_LABELS: Record<MemoryKind, string> = {
  preference: "偏好",
  profile: "画像",
  context: "背景",
};

export const ORIGIN_LABELS: Record<MemoryOrigin, string> = {
  manual: "手动维护",
  extracted: "自动提取",
};

/** 顺序即页面分组顺序：先看得见“怎么回答”，再看得见“我是谁” */
export const KIND_ORDER: MemoryKind[] = ["preference", "profile", "context"];

export function sortMemories(items: MemoryRow[]): MemoryRow[] {
  return [...items].sort((left, right) => {
    if (left.is_pinned !== right.is_pinned) return left.is_pinned ? -1 : 1;
    return momentOf(right) - momentOf(left);
  });
}

export function groupMemories(items: MemoryRow[]): { kind: MemoryKind; items: MemoryRow[] }[] {
  return KIND_ORDER.map((kind) => ({
    kind,
    items: items.filter((item) => item.kind === kind),
  })).filter((group) => group.items.length > 0);
}

export function formatMoment(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  const sameYear = date.getFullYear() === new Date().getFullYear();
  return new Intl.DateTimeFormat("zh-CN", {
    year: sameYear ? undefined : "numeric",
    month: "numeric",
    day: "numeric",
  }).format(date);
}

export function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : "操作失败";
}

function momentOf(item: MemoryRow): number {
  const iso = item.last_used_at ?? item.created_at;
  const value = new Date(iso).getTime();
  return Number.isNaN(value) ? 0 : value;
}
