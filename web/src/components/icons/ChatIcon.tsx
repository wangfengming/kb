import type { IconProps } from "./types";

/** 会话：气泡轮廓，和侧栏会话行的头像同一形状 */
export function ChatIcon({ size = 15, className }: IconProps) {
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
      <path d="M2.6 4.4a1.8 1.8 0 0 1 1.8-1.8h7.2a1.8 1.8 0 0 1 1.8 1.8v5a1.8 1.8 0 0 1-1.8 1.8H7l-3 2.4v-2.4h-.6a.8.8 0 0 1-.8-.8Z" />
    </svg>
  );
}
