import type { IconProps } from "./types";

export function ChevronIcon({ size = 12, className }: IconProps) {
  return (
    <svg
      className={className}
      width={size}
      height={size}
      viewBox="0 0 16 16"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.5"
      aria-hidden="true"
    >
      <path d="m4.4 6.2 3.6 3.6 3.6-3.6" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}
