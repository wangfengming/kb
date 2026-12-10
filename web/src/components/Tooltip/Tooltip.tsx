import { useState } from "react";
import type { ReactNode } from "react";

import cx from "classnames";

import styles from "./Tooltip.module.scss";

interface Props {
  /** 提示文案；触发元素自身仍要有 aria-label，提示只负责视觉说明 */
  label: string;
  /** 提示相对触发元素的位置；默认在上方 */
  placement?: "top" | "bottom";
  children: ReactNode;
}

/**
 * 轻量提示：悬停或键盘聚焦触发元素时在正上方显示。
 *
 * 不用原生 title——浏览器要等一两秒、样式不可控、触摸端完全不出现。
 */
export function Tooltip({ label, placement = "top", children }: Props) {
  const [open, setOpen] = useState(false);

  return (
    <span
      className={styles.root}
      onMouseEnter={() => setOpen(true)}
      onMouseLeave={() => setOpen(false)}
      onFocus={() => setOpen(true)}
      onBlur={() => setOpen(false)}
    >
      {children}
      {open && (
        <span className={cx(styles.tip, placement === "bottom" && styles.tipBottom)} role="tooltip">
          {label}
        </span>
      )}
    </span>
  );
}
