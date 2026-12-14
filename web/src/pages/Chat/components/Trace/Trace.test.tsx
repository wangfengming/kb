import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, jest } from "@jest/globals";

import type { ChatStep } from "@/api/types";

import { Trace } from "./Trace";

const runningStep: ChatStep = {
  kind: "thinking",
  title: "识别问题",
  detail: null,
  duration_ms: null,
  running: true,
};

// 旧消息或瞬时记录没有 running 字段：耗时为空但并不是正在执行
const finishedStep: ChatStep = {
  kind: "thinking",
  title: "补全追问",
  detail: "现在看下呢 → 现在能确认我是否已转正吗？",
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

  it("没有 running 标记的步骤不显示执行中", () => {
    render(<Trace steps={[finishedStep]} isStreaming />);

    // 没有正在执行的步骤时，头部不能把瞬时记录当成运行中
    expect(screen.getByText("1 步")).toBeTruthy();

    fireEvent.click(screen.getByText("思考中"));

    expect(screen.getByText("补全追问")).toBeTruthy();
    expect(screen.queryByText(/执行中/)).toBeNull();
  });

  it("流式结束后残留的 running 标记不再显示执行中", () => {
    render(<Trace steps={[runningStep]} />);

    fireEvent.click(screen.getByText("已思考"));

    expect(screen.queryByText(/执行中/)).toBeNull();
  });
});
