import { act, fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, jest } from "@jest/globals";

import { RenameConversationDialog } from "./RenameConversationDialog";

function renderDialog(onSubmit: (title: string) => Promise<boolean>): { onClose: jest.Mock } {
  const onClose = jest.fn();
  render(<RenameConversationDialog initialTitle="旧标题" onClose={onClose} onSubmit={onSubmit} />);
  return { onClose };
}

describe("RenameConversationDialog", () => {
  it("提交时去掉首尾空格并关闭弹窗", async () => {
    const onSubmit = jest.fn((_title: string) => Promise.resolve(true));
    const { onClose } = renderDialog(onSubmit);

    fireEvent.change(screen.getByLabelText("会话标题"), { target: { value: "  新标题  " } });
    await act(async () => {
      fireEvent.submit(screen.getByRole("dialog"));
    });

    expect(onSubmit).toHaveBeenCalledWith("新标题");
    expect(onClose).toHaveBeenCalled();
  });

  it("保存失败留在弹窗并提示重试", async () => {
    const onSubmit = jest.fn((_title: string) => Promise.resolve(false));
    const { onClose } = renderDialog(onSubmit);

    await act(async () => {
      fireEvent.submit(screen.getByRole("dialog"));
    });

    expect(onClose).not.toHaveBeenCalled();
    expect(screen.getByRole("alert").textContent).toContain("重命名失败");
  });

  it("标题为空时确定按钮不可用，也不发起提交", async () => {
    const onSubmit = jest.fn((_title: string) => Promise.resolve(true));
    renderDialog(onSubmit);

    fireEvent.change(screen.getByLabelText("会话标题"), { target: { value: "   " } });
    const confirm = screen.getByRole("button", { name: "确定" }) as HTMLButtonElement;
    expect(confirm.disabled).toBe(true);

    await act(async () => {
      fireEvent.submit(screen.getByRole("dialog"));
    });
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it("Esc 取消", () => {
    const { onClose } = renderDialog(jest.fn((_title: string) => Promise.resolve(true)));

    fireEvent.keyDown(document, { key: "Escape" });

    expect(onClose).toHaveBeenCalled();
  });
});
