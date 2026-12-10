import { act, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "@jest/globals";

import { DialogHost } from "./DialogHost";
import { settleDialog, showDialog } from "./showDialog";

afterEach(() => {
  act(() => settleDialog(false));
});

describe("DialogHost", () => {
  it("打开后焦点进入弹窗，Esc 按取消关闭", async () => {
    render(<DialogHost />);
    let pending: Promise<boolean> | undefined;
    act(() => {
      pending = showDialog({ title: "删除文档", description: "删除后不可恢复" });
    });

    expect(screen.getByRole("dialog")).toBeTruthy();
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "确定" }));

    act(() => {
      window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
    });

    await expect(pending).resolves.toBe(false);
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("连续两次 showDialog 时焦点仍留在弹窗内", () => {
    render(
      <>
        <button>触发按钮</button>
        <DialogHost />
      </>,
    );
    const trigger = screen.getByRole("button", { name: "触发按钮" });
    trigger.focus();

    act(() => {
      showDialog({ title: "第一个" });
    });
    act(() => {
      showDialog({ title: "第二个" });
    });

    expect(screen.getByRole("dialog").textContent).toContain("第二个");
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "确定" }));
  });
});
