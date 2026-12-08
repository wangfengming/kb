import type { KeyboardEvent } from "react";

import type { MemoryKind } from "@/api/types";
import { cx } from "@/utils/cx";

import { KIND_LABELS, KIND_ORDER } from "../utils";
import styles from "./KindPicker.module.scss";

interface Props {
  value: MemoryKind;
  onChange: (kind: MemoryKind) => void;
}

function directionOf(key: string): number {
  if (key === "ArrowRight" || key === "ArrowDown") return 1;
  if (key === "ArrowLeft" || key === "ArrowUp") return -1;
  return 0;
}

/** 三个类型是固定单选，用分段控件代替原生下拉：选项一次全可见，不弹系统菜单 */
export function KindPicker({ value, onChange }: Props) {
  function handleKeyDown(event: KeyboardEvent<HTMLDivElement>): void {
    const direction = directionOf(event.key);
    if (!direction) return;
    event.preventDefault();
    const index = (KIND_ORDER.indexOf(value) + direction + KIND_ORDER.length) % KIND_ORDER.length;
    onChange(KIND_ORDER[index]);
    // 键盘移动后焦点要跟着选中项走，否则 roving tabIndex 会停在旧按钮上
    const options = event.currentTarget.querySelectorAll<HTMLButtonElement>('[role="radio"]');
    options[index]?.focus();
  }

  return (
    <div className={styles.root} role="radiogroup" aria-label="记忆类型" onKeyDown={handleKeyDown}>
      {KIND_ORDER.map((kind) => {
        const isActive = kind === value;
        return (
          <button
            key={kind}
            type="button"
            role="radio"
            aria-checked={isActive}
            tabIndex={isActive ? 0 : -1}
            className={cx(styles.option, isActive && styles.active)}
            onClick={() => onChange(kind)}
          >
            {KIND_LABELS[kind]}
          </button>
        );
      })}
    </div>
  );
}
