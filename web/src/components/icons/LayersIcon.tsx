import type { IconProps } from "./types";

export function LayersIcon({ size = 13, className }: IconProps) {
  return (
    <svg
      className={className}
      width={size}
      height={size}
      viewBox="0 0 16 16"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.4"
      aria-hidden="true"
    >
      <path d="M8 2.6 13.4 5.4 8 8.2 2.6 5.4 8 2.6Z" strokeLinejoin="round" />
      <path d="M2.6 8.4 8 11.2l5.4-2.8" strokeLinejoin="round" />
      <path d="M2.6 11.2 8 14l5.4-2.8" strokeLinejoin="round" />
    </svg>
  );
}
