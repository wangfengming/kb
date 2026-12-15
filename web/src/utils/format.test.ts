import { describe, expect, it } from "@jest/globals";

import { formatClock, formatDuration, formatSize, formatTokens } from "./format";

describe("格式化工具", () => {
  it("formatSize 统一输出 KB 或 MB", () => {
    expect(formatSize(1)).toBe("1 KB");
    expect(formatSize(1024 * 1024)).toBe("1.0 MB");
  });

  it("formatTokens 按量级缩写，避免进位时输出 1000k", () => {
    expect(formatTokens(999)).toBe("999");
    expect(formatTokens(1_500)).toBe("1.5k");
    expect(formatTokens(999_499)).toBe("999k");
    expect(formatTokens(999_999)).toBe("1.0M");
    expect(formatTokens(1_500_000)).toBe("1.5M");
  });

  it("formatDuration 输出小时、分钟、秒的中文结构", () => {
    expect(formatDuration(3_200)).toBe("3.2秒");
    expect(formatDuration(303_200)).toBe("5分钟3.2秒");
    expect(formatDuration(4_210_500)).toBe("1小时10分钟10.5秒");
  });

  it("formatClock 当天只留时分，更早补上日期，缺失或非法值返回空串", () => {
    const now = new Date(2026, 11, 15, 10, 0);
    const lateYesterday = new Date(2026, 11, 14, 23, 50).toISOString();
    expect(formatClock(new Date(2026, 11, 15, 9, 5).toISOString(), now)).toBe("09:05");
    expect(formatClock(new Date(2026, 11, 15, 0, 0).toISOString(), now)).toBe("00:00");
    expect(formatClock(lateYesterday, now)).toBe("昨天 23:50");
    // 刚过零点仍是「昨天」：按日历日算，不是 24 小时滑动窗口
    expect(formatClock(lateYesterday, new Date(2026, 11, 15, 0, 5))).toBe("昨天 23:50");
    expect(formatClock(new Date(2026, 11, 13, 8, 0).toISOString(), now)).toBe("12月13日 08:00");
    expect(formatClock(new Date(2025, 11, 15, 16, 48).toISOString(), now)).toBe("2025年12月15日 16:48");
    expect(formatClock(undefined, now)).toBe("");
    expect(formatClock("不是时间", now)).toBe("");
  });
});
