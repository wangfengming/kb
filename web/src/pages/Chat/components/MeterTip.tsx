import type { ContextUsage, CumulativeUsage } from "@/api/types";
import cx from "classnames";
import { formatTokens } from "@/utils/format";

import styles from "./MeterTip.module.scss";

interface Props {
  context: ContextUsage;
  cumulative: CumulativeUsage;
}

export function MeterTip({ context, cumulative }: Props) {
  const percent = Math.round(Math.min(1, Math.max(0, context.ratio)) * 100);
  const isDue = context.ratio >= 1;

  return (
    <>
      <p className={styles.head}>
        <span>上下文用量</span>
        <strong className={cx(isDue && styles.warn)}>{percent}%</strong>
      </p>
      <p className={styles.line}>
        <span className={styles.muted}>已用</span>
        <span>
          {formatTokens(context.used_tokens)} / {formatTokens(context.compaction_at_tokens)}
        </span>
      </p>
      <p className={cx(styles.line, isDue && styles.warn)}>
        {isDue ? "已到压缩水位" : `距自动压缩还剩 ${formatTokens(context.remaining_tokens)}`}
      </p>
      <p className={cx(styles.line, styles.muted)}>
        硬上限 {formatTokens(context.hard_ceiling_tokens)}
      </p>
      <div className={styles.divider} />
      <p className={cx(styles.line, styles.muted)}>本会话累计</p>
      <p className={styles.line}>
        <span className={styles.muted}>输入</span>
        <span>{formatTokens(cumulative.input_tokens)}</span>
      </p>
      <p className={styles.line}>
        <span className={styles.muted}>输出</span>
        <span>{formatTokens(cumulative.output_tokens)}</span>
      </p>
      <p className={styles.line}>
        <span className={styles.muted}>缓存命中</span>
        <span>
          {formatTokens(cumulative.cache_hit_tokens)}
          {cumulative.input_tokens > 0 &&
            `（${(cumulative.cache_hit_ratio * 100).toFixed(1)}%）`}
        </span>
      </p>
      <p className={styles.line}>
        <span className={styles.muted}>缓存未命中</span>
        <span>{formatTokens(cumulative.cache_miss_tokens)}</span>
      </p>
    </>
  );
}
