import {
  useEffect,
  useRef,
  useState,
  type CSSProperties,
  type KeyboardEvent as ReactKeyboardEvent,
  type MouseEvent as ReactMouseEvent,
} from "react";

import cx from "classnames";
import { MoreIcon } from "@/icons/MoreIcon";

import styles from "./ConversationMenu.module.scss";

interface Props {
  id: string;
  title: string;
  onRename: (id: string, title: string) => void;
  onDelete: (id: string, title: string) => void;
}

/** 会话行的 ⋯ 菜单：删除这类破坏性操作收进菜单，避免在行上误点 */
export function ConversationMenu({ id, title, onRename, onDelete }: Props) {
  const [anchor, setAnchor] = useState<DOMRect | null>(null);
  const rootRef = useRef<HTMLDivElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  /** 键盘打开时把焦点放进第一项；鼠标打开保持焦点在触发行上 */
  const openedByKeyboard = useRef(false);
  const isOpen = anchor !== null;

  useEffect(() => {
    if (!isOpen) return;

    if (openedByKeyboard.current) {
      openedByKeyboard.current = false;
      menuRef.current?.querySelector<HTMLElement>('[role="menuitem"]')?.focus();
    }

    function close(): void {
      setAnchor(null);
    }

    function onPointerDown(event: PointerEvent): void {
      if (rootRef.current?.contains(event.target as Node)) return;
      close();
    }

    function onKeyDown(event: KeyboardEvent): void {
      if (event.key !== "Escape") return;
      close();
      triggerRef.current?.focus();
    }

    document.addEventListener("pointerdown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    // 侧栏滚动或窗口尺寸变化后锚点就失效了，直接收起而不是跟着错位
    window.addEventListener("scroll", close, true);
    window.addEventListener("resize", close);
    return () => {
      document.removeEventListener("pointerdown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
      window.removeEventListener("scroll", close, true);
      window.removeEventListener("resize", close);
    };
  }, [isOpen]);

  function open(rect: DOMRect, byKeyboard: boolean): void {
    openedByKeyboard.current = byKeyboard;
    setAnchor(rect);
  }

  function toggle(event: ReactMouseEvent<HTMLButtonElement>): void {
    if (isOpen) {
      setAnchor(null);
      return;
    }
    // detail 为 0 是键盘 Enter/Space 触发的 click
    open(event.currentTarget.getBoundingClientRect(), event.detail === 0);
  }

  function onTriggerKeyDown(event: ReactKeyboardEvent<HTMLButtonElement>): void {
    if (event.key !== "ArrowDown" || isOpen) return;
    event.preventDefault();
    const rect = triggerRef.current?.getBoundingClientRect();
    if (rect) open(rect, true);
  }

  function onMenuKeyDown(event: ReactKeyboardEvent<HTMLDivElement>): void {
    const items = [...(menuRef.current?.querySelectorAll<HTMLElement>('[role="menuitem"]') ?? [])];
    if (!items.length) return;
    const current = items.indexOf(document.activeElement as HTMLElement);
    let next: number;
    if (event.key === "ArrowDown") next = current < 0 ? 0 : (current + 1) % items.length;
    else if (event.key === "ArrowUp") next = current <= 0 ? items.length - 1 : current - 1;
    else if (event.key === "Home") next = 0;
    else if (event.key === "End") next = items.length - 1;
    else return;
    event.preventDefault();
    items[next].focus();
  }

  function pick(action: (id: string, title: string) => void): void {
    setAnchor(null);
    action(id, title);
  }

  // 固定定位：侧栏有滚动容器，菜单跟着行滚动会被裁掉；靠近底部时向上展开
  const menuStyle: CSSProperties = {};
  if (anchor) {
    menuStyle.right = window.innerWidth - anchor.right;
    if (anchor.bottom > window.innerHeight * 0.6) {
      menuStyle.bottom = window.innerHeight - anchor.top + 4;
    } else {
      menuStyle.top = anchor.bottom + 4;
    }
  }

  return (
    <div ref={rootRef} className={styles.root}>
      <button
        ref={triggerRef}
        type="button"
        className={styles.trigger}
        data-conversation-actions
        data-conversation-menu={id}
        aria-label={`会话操作 ${title}`}
        aria-haspopup="menu"
        aria-expanded={isOpen}
        onClick={toggle}
        onKeyDown={onTriggerKeyDown}
      >
        <MoreIcon />
      </button>
      {anchor && (
        <div
          ref={menuRef}
          className={styles.menu}
          style={menuStyle}
          role="menu"
          aria-label="会话操作"
          onKeyDown={onMenuKeyDown}
        >
          <button type="button" role="menuitem" className={styles.action} onClick={() => pick(onRename)}>
            重命名
          </button>
          <button
            type="button"
            role="menuitem"
            className={cx(styles.action, styles.danger)}
            onClick={() => pick(onDelete)}
          >
            删除会话
          </button>
        </div>
      )}
    </div>
  );
}
