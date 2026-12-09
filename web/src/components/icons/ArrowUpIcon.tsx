import type { IconProps } from "./types";

export function ArrowUpIcon({ size = 17, className }: IconProps) {
  return (
    <svg
      className={className}
      width={size}
      height={size}
      viewBox="0 0 16 16"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.6"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d="M8 13V3.4M8 3.4 3.9 7.5M8 3.4l4.1 4.1" />
    </svg>
  );
}
