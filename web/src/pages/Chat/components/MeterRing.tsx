import type { ContextUsage } from "@/api/types";
import cx from "classnames";

import styles from "./MeterRing.module.scss";

const SIZE = 22;
const STROKE = 2.4;
const RADIUS = (SIZE - STROKE) / 2;
const CIRCUMFERENCE = 2 * Math.PI * RADIUS;

interface Props {
  context: ContextUsage | null;
}

export function MeterRing({ context }: Props) {
  const ratio = context ? Math.min(1, Math.max(0, context.ratio)) : 0;
  const isDue = Boolean(context && context.ratio >= 1);

  return (
    <svg width={SIZE} height={SIZE} viewBox={`0 0 ${SIZE} ${SIZE}`} aria-hidden="true">
      <circle
        className={styles.track}
        cx={SIZE / 2}
        cy={SIZE / 2}
        r={RADIUS}
        fill="none"
        strokeWidth={STROKE}
      />
      {/* 低于 1% 时圆弧只有圆头一个点，看起来像加载态，直接留空环 */}
      {ratio >= 0.01 && (
        <circle
          className={cx(styles.value, isDue && styles.due)}
          cx={SIZE / 2}
          cy={SIZE / 2}
          r={RADIUS}
          fill="none"
          strokeWidth={STROKE}
          strokeLinecap="round"
          strokeDasharray={CIRCUMFERENCE}
          strokeDashoffset={CIRCUMFERENCE * (1 - ratio)}
          transform={`rotate(-90 ${SIZE / 2} ${SIZE / 2})`}
        />
      )}
    </svg>
  );
}
