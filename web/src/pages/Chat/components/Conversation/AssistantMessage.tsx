import { memo } from "react";

import cx from "classnames";
import { Markdown } from "@/components/Markdown/Markdown";
import { Tooltip } from "@/components/Tooltip/Tooltip";
import { CopyIcon } from "@/icons/CopyIcon";
import { ContinueIcon } from "@/icons/ContinueIcon";
import { LayersIcon } from "@/icons/LayersIcon";
import { RefreshIcon } from "@/icons/RefreshIcon";

import type { Message } from "../../store";
import { useCopy } from "../../useCopy";
import { ROUTE_LABEL } from "../../utils";
import { Trace } from "../Trace/Trace";
import { ContinuingMarkdown } from "./ContinuingMarkdown";
import actions from "./MessageActions.module.scss";
import styles from "./AssistantMessage.module.scss";

interface Props {
  message: Message;
  onShowSources: (messageId: string) => void;
  onRegenerate?: () => void;
  onContinue?: (messageId: string) => void;
  /** 这一条正在续写：正文由流式叶子追加，停止标记先不显示 */
  isContinuing?: boolean;
}

export const AssistantMessage = memo(function AssistantMessage({
  message,
  onShowSources,
  onRegenerate,
  onContinue,
  isContinuing,
}: Props) {
  const { isCopied, copy } = useCopy(message.content);
  const sources = message.sources ?? [];

  return (
    <article className={styles.root}>
      <Trace steps={message.steps ?? []} />
      {isContinuing ? <ContinuingMarkdown base={message.content} /> : <Markdown text={message.content} />}
      <div className={styles.actions}>
        {message.stopped && !isContinuing && <span className={styles.stopped}>已停止生成</span>}
        {sources.length > 0 && (
          <button className={styles.cite} onClick={() => onShowSources(message.id)}>
            <LayersIcon />
            {sources.length} 条引用
          </button>
        )}
        {/* 续写中正文还在变，复制到的是半截之外的旧内容，先不给入口 */}
        {!isContinuing && (
          <Tooltip label="复制回答" placement="bottom">
            <button className={cx(actions.button, isCopied && actions.done)} aria-label="复制回答" onClick={copy}>
              {isCopied ? <span className={actions.copied}>已复制</span> : <CopyIcon />}
            </button>
          </Tooltip>
        )}
        {onRegenerate && (
          <Tooltip label="重新生成" placement="bottom">
            <button className={actions.button} aria-label="重新生成" onClick={onRegenerate}>
              <RefreshIcon />
            </button>
          </Tooltip>
        )}
        {onContinue && (
          <Tooltip label="继续生成" placement="bottom">
            <button className={actions.button} aria-label="继续生成" onClick={() => onContinue(message.id)}>
              <ContinueIcon />
            </button>
          </Tooltip>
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
