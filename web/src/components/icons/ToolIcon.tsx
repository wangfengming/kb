import type { IconProps } from "./types";

export function ToolIcon({ size = 14, className }: IconProps) {
  return (
    <svg
      className={className}
      width={size}
      height={size}
      viewBox="0 0 16 16"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.3"
      strokeLinecap="round"
      aria-hidden="true"
    >
      <path
        d="M10.2 2.6a3.4 3.4 0 0 0-4.1 4.3L2.6 10.4a1.6 1.6 0 1 0 2.2 2.2l3.5-3.5a3.4 3.4 0 0 0 4.3-4.1L10.6 6.9 9.1 5.4l1.1-2.8Z"
        strokeLinejoin="round"
      />
    </svg>
  );
}
