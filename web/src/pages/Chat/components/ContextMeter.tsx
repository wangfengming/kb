import { useId } from "react";

import type { ConversationUsage } from "@/api/types";
import { formatTokens } from "@/utils/format";

import { MeterRing } from "./MeterRing";
import { MeterTip } from "./MeterTip";
import styles from "./ContextMeter.module.scss";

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
          <p className={styles.empty}>发送第一条消息后开始统计上下文与 token 用量</p>
        )}
      </div>
    </div>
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
