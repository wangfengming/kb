import { act, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, jest } from "@jest/globals";

import type { ChatStep } from "@/api/types";

import { Trace } from "./Trace";

const runningStep: ChatStep = {
  kind: "thinking",
  title: "识别问题",
  detail: null,
  duration_ms: null,
};

describe("Trace", () => {
  beforeEach(() => {
    jest.useFakeTimers();
    jest.setSystemTime(0);
  });

  afterEach(() => {
    jest.useRealTimers();
  });

  it("执行中步骤的已用时随时间更新", () => {
    render(<Trace steps={[runningStep]} isStreaming />);

    expect(screen.getByText(/已用时0\.0秒/)).toBeTruthy();

    act(() => {
      jest.advanceTimersByTime(100);
    });

    expect(screen.getByText(/已用时0\.1秒/)).toBeTruthy();
  });
});
