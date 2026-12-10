export function formatSize(bytes: number): string {
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

/** 消息时间只保留时分；缺失或非法值返回空串，由调用方决定不渲染 */
export function formatClock(iso: string | undefined): string {
  if (!iso) return "";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  return new Intl.DateTimeFormat("zh-CN", { hour: "2-digit", minute: "2-digit", hour12: false }).format(date);
}

/** token 数按 k/M 缩写；万位以内保留一位小数，十万位起取整，避免读数过长。 */
export function formatTokens(count: number): string {
  const value = Math.max(0, Math.round(count));
  if (value < 1000) return String(value);
  // 先按 k 取整再判单位，避免 999_999 输出成 1000k
  const thousands = Math.round(value / 1000);
  if (thousands < 1000) {
    return value < 100_000 ? `${(value / 1000).toFixed(1)}k` : `${thousands}k`;
  }
  return `${(value / 1_000_000).toFixed(1)}M`;
}

/**
 * 时长统一按秒输出，保留一位小数：3.2秒 / 5分钟3.2秒 / 1小时10分钟10.5秒。
 *
 * 不出现毫秒，避免同一处出现两种量级；小时和分钟是整数，只有秒带小数。
 */
export function formatDuration(ms: number): string {
  const total = Math.max(0, ms) / 1000;
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const seconds = `${(total % 60).toFixed(1)}秒`;
  if (hours > 0) {
    return minutes > 0 ? `${hours}小时${minutes}分钟${seconds}` : `${hours}小时${seconds}`;
  }
  return minutes > 0 ? `${minutes}分钟${seconds}` : seconds;
}
