import type { IconProps } from "./types";

/** 联网：地球，用经纬线表示“公网”而不是“设置” */
export function GlobeIcon({ size = 15, className }: IconProps) {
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
      <circle cx="8" cy="8" r="6.2" />
      <path d="M1.8 8h12.4M8 1.8c1.7 2 2.6 4 2.6 6.2S9.7 12.2 8 14.2C6.3 12.2 5.4 10.2 5.4 8S6.3 3.8 8 1.8Z" />
    </svg>
  );
}
