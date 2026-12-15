import { useState } from "react";
import type { ReactNode, RefObject } from "react";

import cx from "classnames";

import type { Message } from "../../store";
import { SourcePanel } from "../Sources/SourcePanel";
import { TurnIndicator } from "./TurnIndicator";
import styles from "./ConversationMessages.module.scss";

interface Props {
  messages: Message[];
  scrollRef: RefObject<HTMLDivElement | null>;
  isEmpty: boolean;
  children: (showSources: (messageId: string) => void) => ReactNode;
}

/** 消息与右侧过程 / 引用面板。外层按会话 id 重建本组件，引用面板不会跨会话复活。 */
export function ConversationMessages({ messages, scrollRef, isEmpty, children }: Props) {
  const [sourceMessageId, setSourceMessageId] = useState<string | null>(null);
  const sourceMessage = sourceMessageId ? messages.find((message) => message.id === sourceMessageId) : undefined;
  const sources = sourceMessage?.sources ?? null;

  return (
    <>
      <div className={cx(styles.messages, isEmpty && styles.emptyMessages)}>{children(setSourceMessageId)}</div>
      {!sources && <TurnIndicator messages={messages} scrollRef={scrollRef} />}
      {sources && (
        <div className={styles.side}>
          {/* 按消息重建：展开状态是面板内部 state，换一条消息的引用不能沿用上一条的展开项 */}
          <SourcePanel key={sourceMessageId} sources={sources} onClose={() => setSourceMessageId(null)} />
        </div>
      )}
    </>
  );
}
