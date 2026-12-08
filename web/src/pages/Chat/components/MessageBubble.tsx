import { memo, useState } from "react";

import type { Source } from "@/api/types";
import { Markdown } from "@/components/Markdown";
import { cx } from "@/utils/cx";

import type { Message } from "../store";
import { ROUTE_LABEL } from "../utils";
import { Trace } from "./Trace";
import styles from "./MessageBubble.module.scss";

interface Props {
  message: Message;
  onShowSources: (sources: Source[]) => void;
  onRegenerate?: () => void;
}

export const MessageBubble = memo(function MessageBubble({
  message,
  onShowSources,
  onRegenerate,
}: Props) {
  const [isCopied, setIsCopied] = useState(false);

  if (message.role === "user") {
    return (
      // 轮次指示器靠这个属性在滚动容器里量位置
      <article className={styles.user} data-turn-anchor={message.id}>
        <p className={styles.plain}>{message.content}</p>
      </article>
    );
  }

  const sources = message.sources ?? [];

  async function copy(): Promise<void> {
    try {
      await navigator.clipboard.writeText(message.content);
      setIsCopied(true);
      window.setTimeout(() => setIsCopied(false), 1600);
    } catch {
      setIsCopied(false);
    }
  }

  return (
    <article className={styles.assistant}>
      <Trace steps={message.steps ?? []} />
      <Markdown text={message.content} />
      <div className={styles.actions}>
        {sources.length > 0 && (
          <button className={styles.cite} onClick={() => onShowSources(sources)}>
            <LayersIcon />
            {sources.length} 条引用
          </button>
        )}
        <button
          className={cx(styles.action, isCopied && styles.actionDone)}
          title="复制回答"
          aria-label="复制回答"
          onClick={() => void copy()}
        >
          {isCopied ? <span className={styles.copied}>已复制</span> : <CopyIcon />}
        </button>
        {onRegenerate && (
          <button
            className={styles.action}
            title="重新生成"
            aria-label="重新生成"
            onClick={onRegenerate}
          >
            <RefreshIcon />
          </button>
        )}
        {message.route && (
          <span className={styles.route}>
            {ROUTE_LABEL[message.route]}
            {message.degraded ? "（已降级）" : ""}
          </span>
        )}
      </div>
    </article>
  );
});

function LayersIcon() {
  return (
    <svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" aria-hidden="true">
      <path d="M8 2.6 13.4 5.4 8 8.2 2.6 5.4 8 2.6Z" strokeLinejoin="round" />
      <path d="M2.6 8.4 8 11.2l5.4-2.8" strokeLinejoin="round" />
      <path d="M2.6 11.2 8 14l5.4-2.8" strokeLinejoin="round" />
    </svg>
  );
}

function CopyIcon() {
  return (
    <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.3" aria-hidden="true">
      <rect x="5.6" y="5.6" width="8" height="8" rx="1.6" />
      <path d="M10.4 5.6V4a1.6 1.6 0 0 0-1.6-1.6H4A1.6 1.6 0 0 0 2.4 4v4.8A1.6 1.6 0 0 0 4 10.4h1.6" />
    </svg>
  );
}

function RefreshIcon() {
  return (
    <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.3" aria-hidden="true">
      <path d="M13.2 8a5.2 5.2 0 1 1-1.6-3.7" strokeLinecap="round" />
      <path d="M13.4 2.6v3.2h-3.2" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

