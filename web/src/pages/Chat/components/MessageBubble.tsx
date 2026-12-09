import { memo, useState } from "react";

import type { Source } from "@/api/types";
import { Markdown } from "@/components/Markdown";
import { CopyIcon } from "@/icons/CopyIcon";
import { LayersIcon } from "@/icons/LayersIcon";
import { RefreshIcon } from "@/icons/RefreshIcon";
import cx from "classnames";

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

