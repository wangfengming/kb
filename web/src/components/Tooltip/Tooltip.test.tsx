import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it } from "@jest/globals";

import { Tooltip } from "./Tooltip";

describe("Tooltip", () => {
  it("悬停显示文案，移出后消失", () => {
    const { container } = render(
      <Tooltip label="复制提问">
        <button aria-label="复制提问">复制</button>
      </Tooltip>,
    );
    const root = container.firstElementChild as HTMLElement;

    expect(screen.queryByRole("tooltip")).toBeNull();
    fireEvent.mouseOver(root);
    expect(screen.getByRole("tooltip").textContent).toBe("复制提问");
    fireEvent.mouseOut(root);
    expect(screen.queryByRole("tooltip")).toBeNull();
  });

  it("键盘聚焦同样显示，失焦后消失", () => {
    render(
      <Tooltip label="编辑提问">
        <button aria-label="编辑提问">编辑</button>
      </Tooltip>,
    );
    const button = screen.getByRole("button");

    fireEvent.focus(button);
    expect(screen.getByRole("tooltip").textContent).toBe("编辑提问");
    fireEvent.blur(button);
    expect(screen.queryByRole("tooltip")).toBeNull();
  });
});
