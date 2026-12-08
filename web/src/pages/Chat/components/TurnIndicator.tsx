import { useEffect, useMemo, useRef, useState } from "react";
import type { RefObject } from "react";

import { cx } from "@/utils/cx";

import type { Message } from "../store";
import styles from "./TurnIndicator.module.scss";

interface Props {
  messages: Message[];
  scrollRef: RefObject<HTMLDivElement | null>;
}

/** 一轮 = 一条用户提问及其后的回答，标题取提问首句 */
interface Turn {
  id: string;
  title: string;
}

/** 视口上半部分内出现的轮次算「正在看」，再往上就落到前一轮 */
const PROBE_RATIO = 0.5;
/** 距底部这个像素内一律算最后一轮：短会话撑不满视口时也要有「当前」 */
const BOTTOM_SLACK = 8;
/** 跳转后给上一轮留出的余量，避免目标提问贴着顶边 */
const JUMP_GAP = 12;

export function TurnIndicator({ messages, scrollRef }: Props) {
  const turns = useMemo(() => collectTurns(messages), [messages]);
  const [activeIndex, setActiveIndex] = useState<number | null>(null);
  const [isOpen, setIsOpen] = useState(false);
  const railRef = useRef<HTMLElement>(null);
  const panelRef = useRef<HTMLDivElement>(null);
  const active = activeIndex ?? turns.length - 1;

  // 轮次位置只能从 DOM 量：解析、引用面板、流式内容都会改变高度，没有稳定的模型值可算
  useEffect(() => {
    const root = scrollRef.current;
    if (!root) return;

    let frame = 0;
    const apply = (): void => {
      frame = 0;
      setActiveIndex(resolveActiveTurn(root, turns));
    };
    const schedule = (): void => {
      if (frame) return;
      frame = requestAnimationFrame(apply);
    };

    apply();
    root.addEventListener("scroll", schedule, { passive: true });
    window.addEventListener("resize", schedule);
    return () => {
      root.removeEventListener("scroll", schedule);
      window.removeEventListener("resize", schedule);
      if (frame) cancelAnimationFrame(frame);
    };
  }, [scrollRef, turns]);

  // 轮次多了，轨道和面板都会把当前轮挤出可视区；当前轮一变就滚到最近可见位置
  useEffect(() => {
    const container = isOpen ? panelRef.current : railRef.current;
    container?.querySelector<HTMLElement>('[data-active="true"]')?.scrollIntoView({ block: "nearest" });
  }, [isOpen, active]);

  if (turns.length < 2) return null;

  function jumpTo(index: number): void {
    const root = scrollRef.current;
    const turn = turns[index];
    if (!root || !turn) return;
    const anchor = root.querySelector<HTMLElement>(`[data-turn-anchor="${turn.id}"]`);
    if (!anchor) return;
    const top =
      anchor.getBoundingClientRect().top - root.getBoundingClientRect().top + root.scrollTop - JUMP_GAP;
    root.scrollTo({
      top: Math.max(top, 0),
      behavior: prefersReducedMotion() ? "auto" : "smooth",
    });
    setActiveIndex(index);
    // 跳转后保持展开：指针还在轨道上不会重新触发 mouseenter，收起就再也打不开了
  }

  return (
    <div
      className={styles.spot}
      onMouseEnter={() => setIsOpen(true)}
      onMouseLeave={() => setIsOpen(false)}
    >
      <nav className={styles.rail} ref={railRef} aria-label="会话轮次">
        {turns.map((turn, index) => (
          <button
            key={turn.id}
            type="button"
            className={cx(styles.tick, index === active && styles.tickActive)}
            aria-label={`第 ${index + 1} 轮：${turn.title}`}
            aria-current={index === active}
            data-active={index === active}
            onClick={() => jumpTo(index)}
          >
            <span className={styles.bar} />
          </button>
        ))}
      </nav>

      {isOpen && (
        <div className={styles.panel} ref={panelRef} role="group" aria-label="轮次列表">
          {turns.map((turn, index) => (
            <button
              key={turn.id}
              type="button"
              className={cx(styles.row, index === active && styles.rowActive)}
              title={turn.title}
              aria-current={index === active}
              data-active={index === active}
              onClick={() => jumpTo(index)}
            >
              <span className={styles.rowText}>{turn.title}</span>
              <span className={styles.dash} />
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

function collectTurns(messages: Message[]): Turn[] {
  return messages
    .filter((message) => message.role === "user")
    .map((message) => ({ id: message.id, title: message.content.replace(/\s+/g, " ").trim() }));
}

/** 返回当前视口顶部所在的轮次；贴底时固定为最后一轮 */
function resolveActiveTurn(root: HTMLDivElement, turns: Turn[]): number {
  const last = turns.length - 1;
  if (last < 0) return -1;
  if (root.scrollHeight - root.scrollTop - root.clientHeight <= BOTTOM_SLACK) return last;

  const probe = root.scrollTop + root.clientHeight * PROBE_RATIO;
  const base = root.getBoundingClientRect().top - root.scrollTop;
  let active = 0;
  for (let index = 0; index <= last; index += 1) {
    const anchor = root.querySelector<HTMLElement>(`[data-turn-anchor="${turns[index].id}"]`);
    if (!anchor) continue;
    if (anchor.getBoundingClientRect().top - base <= probe) active = index;
  }
  return active;
}

function prefersReducedMotion(): boolean {
  return window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}
