import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, jest } from "@jest/globals";

import { ConversationMenu } from "./ConversationMenu";

describe("ConversationMenu", () => {
  it("从 ⋯ 菜单进入重命名，并把 id 与标题交给调用方", () => {
    const onRename = jest.fn();
    render(<ConversationMenu id="c1" title="会话标题" onRename={onRename} onDelete={jest.fn()} />);

    fireEvent.click(screen.getByRole("button", { name: "会话操作 会话标题" }));
    fireEvent.click(screen.getByRole("menuitem", { name: "重命名" }));

    expect(onRename).toHaveBeenCalledWith("c1", "会话标题");
    expect(screen.queryByRole("menu")).toBeNull();
  });

  it("删除收在菜单里，Esc 收起", () => {
    const onDelete = jest.fn();
    render(<ConversationMenu id="c1" title="会话标题" onRename={jest.fn()} onDelete={onDelete} />);

    fireEvent.click(screen.getByRole("button", { name: "会话操作 会话标题" }));
    fireEvent.keyDown(document, { key: "Escape" });

    expect(screen.queryByRole("menu")).toBeNull();
    expect(onDelete).not.toHaveBeenCalled();
  });

  it("键盘打开后焦点进第一项，方向键在菜单内循环", () => {
    render(<ConversationMenu id="c1" title="会话标题" onRename={jest.fn()} onDelete={jest.fn()} />);

    fireEvent.click(screen.getByRole("button", { name: "会话操作 会话标题" }), { detail: 0 });
    const items = screen.getAllByRole("menuitem");
    expect(document.activeElement).toBe(items[0]);

    fireEvent.keyDown(items[0], { key: "ArrowDown" });
    expect(document.activeElement).toBe(items[1]);

    fireEvent.keyDown(items[1], { key: "ArrowDown" });
    expect(document.activeElement).toBe(items[0]);
  });
});
