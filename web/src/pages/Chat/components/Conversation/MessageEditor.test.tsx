import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, jest } from "@jest/globals";

import { MessageEditor } from "./MessageEditor";

describe("MessageEditor", () => {
  it("回填原文，回车提交修改后的文本，Esc 取消", () => {
    const onSubmit = jest.fn();
    const onCancel = jest.fn();
    render(<MessageEditor initial="旧问题" onSubmit={onSubmit} onCancel={onCancel} />);

    const input = screen.getByLabelText("编辑提问") as HTMLTextAreaElement;
    expect(input.value).toBe("旧问题");

    fireEvent.change(input, { target: { value: "新问题" } });
    fireEvent.keyDown(input, { key: "Enter" });
    expect(onSubmit).toHaveBeenCalledWith("新问题");

    fireEvent.keyDown(input, { key: "Escape" });
    expect(onCancel).toHaveBeenCalled();
  });

  it("空内容不触发提交，发送按钮禁用", () => {
    const onSubmit = jest.fn();
    render(<MessageEditor initial="旧问题" onSubmit={onSubmit} onCancel={jest.fn()} />);

    const input = screen.getByLabelText("编辑提问");
    fireEvent.change(input, { target: { value: "   " } });
    fireEvent.keyDown(input, { key: "Enter" });

    expect(onSubmit).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "发送" })).toHaveProperty("disabled", true);
  });
});
