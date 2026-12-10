import { describe, expect, it } from "@jest/globals";

import { formatDuration, formatSize, formatTokens } from "./format";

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
});
