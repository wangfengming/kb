import type { RefObject } from "react";

import type { Source } from "@/api/types";

import type { Message } from "../store";
import { MessageBubble } from "./MessageBubble";
import { StreamingBubble } from "./StreamingBubble";
import styles from "./MessageList.module.scss";

interface Props {
  messages: Message[];
  onShowSources: (sources: Source[]) => void;
  scrollRef: RefObject<HTMLDivElement | null>;
  hasOlder: boolean;
  isLoadingOlder: boolean;
  onLoadOlder: () => void;
  onRegenerate: () => void;
  isPending: boolean;
  isLoading: boolean;
}

export function MessageList({
  messages,
  onShowSources,
  scrollRef,
  hasOlder,
  isLoadingOlder,
  onLoadOlder,
  onRegenerate,
  isPending,
  isLoading,
}: Props) {
  const lastIndex = messages.length - 1;

  return (
    <div className={styles.root} ref={scrollRef}>
      {hasOlder && (
        <button className={styles.more} disabled={isLoadingOlder} onClick={onLoadOlder}>
          {isLoadingOlder ? "加载中…" : "加载更早的消息"}
        </button>
      )}
      {isLoading && messages.length === 0 && (
        <div className={styles.skeleton} aria-label="正在加载会话">
          <span className={styles.skeletonLine} />
          <span className={styles.skeletonLine} />
          <span className={styles.skeletonLine} />
        </div>
      )}
      {messages.length === 0 && !isLoading && (
        <div className={styles.empty}>
          <p className={styles.emptyTitle}>你好，问点什么</p>
          <p className={styles.emptyHint}>
            先在文档里上传资料，解析完成后提问。回答会标出引用，点开可核对原文。
          </p>
        </div>
      )}
      {messages.map((message, index) => (
        <MessageBubble
          key={message.id}
          message={message}
          onShowSources={onShowSources}
          onRegenerate={
            message.role === "assistant" && index === lastIndex && !isPending
              ? onRegenerate
              : undefined
          }
        />
      ))}
      <StreamingBubble scrollRef={scrollRef} />
    </div>
  );
}

