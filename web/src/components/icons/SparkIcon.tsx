import type { IconProps } from "./types";

export function SparkIcon({ size = 14, className }: IconProps) {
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
      <path d="M8 2.2 9.4 6.6 13.8 8l-4.4 1.4L8 13.8 6.6 9.4 2.2 8l4.4-1.4L8 2.2Z" strokeLinejoin="round" />
    </svg>
  );
}
