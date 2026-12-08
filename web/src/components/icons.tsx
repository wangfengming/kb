interface IconProps {
  size?: number;
  className?: string;
}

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

/** 公网直连：只画外圈箭头，与“联网搜索”区分开 */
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

export function StopIcon({ size = 14, className }: IconProps) {
  return (
    <svg
      className={className}
      width={size}
      height={size}
      viewBox="0 0 16 16"
      fill="currentColor"
      aria-hidden="true"
    >
      <rect x="4" y="4" width="8" height="8" rx="1.4" />
    </svg>
  );
}

