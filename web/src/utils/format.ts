export function formatSize(bytes: number): string {
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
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

