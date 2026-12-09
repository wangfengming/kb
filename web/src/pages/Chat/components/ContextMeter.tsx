import { useId } from "react";

import type { ContextUsage, ConversationUsage, CumulativeUsage } from "@/api/types";
import { cx } from "@/utils/cx";
import { formatTokens } from "@/utils/format";

import styles from "./ContextMeter.module.scss";

const SIZE = 22;
const STROKE = 2.4;
const RADIUS = (SIZE - STROKE) / 2;
const CIRCUMFERENCE = 2 * Math.PI * RADIUS;

interface Props {
  usage: ConversationUsage | null;
}

/**
 * 输入框右侧的上下文水位环：弧长表示距离自动压缩的进度。
 *
 * 悬停或键盘聚焦展开明细；提示层不接收指针，避免把 hover 抢走后闪动。
 * 这一层只展示服务端算好的数，不在前端重复推断 token。
 */
export function ContextMeter({ usage }: Props) {
  const tipId = useId();
  const context = usage?.context ?? null;
  const cumulative = usage?.cumulative;

  return (
    <div className={styles.root}>
      <button
        type="button"
        className={styles.button}
        aria-label={describe(usage)}
        aria-describedby={tipId}
      >
        <MeterRing context={context} />
      </button>

      <div className={styles.tip} id={tipId} role="tooltip">
        {context && cumulative ? (
          <MeterTip context={context} cumulative={cumulative} />
        ) : (
          <p className={styles.line}>发送第一条消息后开始统计上下文与 token 用量</p>
        )}
      </div>
    </div>
  );
}

function MeterRing({ context }: { context: ContextUsage | null }) {
  const ratio = context ? Math.min(1, Math.max(0, context.ratio)) : 0;
  const isDue = Boolean(context && context.ratio >= 1);

  return (
    <svg width={SIZE} height={SIZE} viewBox={`0 0 ${SIZE} ${SIZE}`} aria-hidden="true">
      <circle
        className={styles.track}
        cx={SIZE / 2}
        cy={SIZE / 2}
        r={RADIUS}
        fill="none"
        strokeWidth={STROKE}
      />
      {/* 低于 1% 时圆弧只有圆头一个点，看起来像加载态，直接留空环 */}
      {ratio >= 0.01 && (
        <circle
          className={cx(styles.value, isDue && styles.due)}
          cx={SIZE / 2}
          cy={SIZE / 2}
          r={RADIUS}
          fill="none"
          strokeWidth={STROKE}
          strokeLinecap="round"
          strokeDasharray={CIRCUMFERENCE}
          strokeDashoffset={CIRCUMFERENCE * (1 - ratio)}
          transform={`rotate(-90 ${SIZE / 2} ${SIZE / 2})`}
        />
      )}
    </svg>
  );
}

function MeterTip({ context, cumulative }: { context: ContextUsage; cumulative: CumulativeUsage }) {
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

function describe(usage: ConversationUsage | null): string {
  if (!usage) return "暂无上下文用量";
  const { context } = usage;
  const percent = Math.round(Math.min(1, context.ratio) * 100);
  const remaining =
    context.remaining_tokens > 0
      ? `，距自动压缩还剩 ${formatTokens(context.remaining_tokens)} tokens`
      : "，已到压缩水位";
  return `上下文已用 ${formatTokens(context.used_tokens)} tokens，占压缩水位 ${percent}%${remaining}`;
}
