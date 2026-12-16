import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, jest } from "@jest/globals";

import type { ChatStep } from "@/api/types";

import { Trace } from "./Trace";
import { TOOL_ICONS, toolIconName } from "./TraceIcon";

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

  it("按工具名区分图标：知识库、联网、历史与压缩各走各的", () => {
    const toolStep = (name?: string): ChatStep => ({
      kind: "tool",
      title: name ?? "未知工具",
      detail: null,
      duration_ms: 12,
      name,
    });

    expect(toolIconName(toolStep("search_knowledge"))).toBe("search_knowledge");
    expect(toolIconName(toolStep("web_search"))).toBe("web_search");
    expect(toolIconName(toolStep("read_url"))).toBe("read_url");
    // 联网搜索与读取链接共用一个地球图标，其余类别各不相同
    expect(TOOL_ICONS.read_url).toBe(TOOL_ICONS.web_search);
    expect(TOOL_ICONS.search_history).not.toBe(TOOL_ICONS.search_knowledge);
    expect(toolIconName(toolStep("search_history"))).toBe("search_history");
    expect(toolIconName(toolStep("search_history_session"))).toBe("search_history_session");
    expect(toolIconName(toolStep("search_history_all"))).toBe("search_history_all");
    // 本会话历史与其他会话必须能一眼分开
    expect(TOOL_ICONS.search_history_session).not.toBe(TOOL_ICONS.search_history_all);
    expect(toolIconName(toolStep("compact_history"))).toBe("compact_history");
    // 旧轨迹没有 name、未来新增工具都退回通用图标
    expect(toolIconName(toolStep())).toBe("tool");
    expect(toolIconName(toolStep("brand_new_tool"))).toBe("tool");
    expect(toolIconName({ ...finishedStep, kind: "thinking" })).toBe("thinking");
  });
});
