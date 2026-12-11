import type { IconProps } from "./types";

export function ContinueIcon({ size = 14, className }: IconProps) {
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
      <path d="M5.2 3.9v8.2l6.6-4.1z" strokeLinejoin="round" />
    </svg>
  );
}
