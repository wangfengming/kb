import type { IconProps } from "./types";

export function RefreshIcon({ size = 14, className }: IconProps) {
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
      <path d="M13.2 8a5.2 5.2 0 1 1-1.6-3.7" strokeLinecap="round" />
      <path d="M13.4 2.6v3.2h-3.2" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}
