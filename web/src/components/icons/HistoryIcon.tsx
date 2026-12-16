import type { IconProps } from "./types";

/** 历史：时钟轮廓，和表示「会话」的气泡区分开 */
export function HistoryIcon({ size = 14, className }: IconProps) {
  return (
    <svg
      className={className}
      width={size}
      height={size}
      viewBox="0 0 16 16"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.3"
      aria-hidden="true"
    >
      <circle cx="8" cy="8" r="5.6" />
      <path d="M8 4.6V8l2.4 1.5" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}
