import type { IconProps } from "./types";

export function SearchIcon({ size = 16, className }: IconProps) {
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
      <circle cx="7" cy="7" r="4.6" />
      <path d="m10.6 10.6 3 3" strokeLinecap="round" />
    </svg>
  );
}
