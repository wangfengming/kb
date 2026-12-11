import type { RefObject } from "react";

import type { Message } from "../../store";
import { isPersistedId, lastUserIndex } from "../../utils";
import { AssistantMessage } from "./AssistantMessage";
import { StreamingBubble } from "./StreamingBubble";
import { UserMessage } from "./UserMessage";
import styles from "./MessageList.module.scss";

interface Props {
  messages: Message[];
  onShowSources: (messageId: string) => void;
  scrollRef: RefObject<HTMLDivElement | null>;
  /** 用户是否停在底部；滚上去看历史时流式内容不再把视图拽回来 */
  followRef: RefObject<boolean>;
  hasOlder: boolean;
  isLoadingOlder: boolean;
  onLoadOlder: () => void;
  onRegenerate: () => void;
  onContinue: (messageId: string) => void;
  /** 正在续写的回答 id；正文由该条消息自己的叶子组件订阅流式状态 */
  continuingId: string | null;
  onEdit: (messageId: string) => void;
  /** 正在就地编辑的提问 id；输入框顶掉那条气泡 */
  editingId: string | null;
  onSubmitEdit: (text: string) => void;
  onCancelEdit: () => void;
  isPending: boolean;
  isLoading: boolean;
}

export function MessageList({
  messages,
  onShowSources,
  scrollRef,
  followRef,
  hasOlder,
  isLoadingOlder,
  onLoadOlder,
  onRegenerate,
  onContinue,
  continuingId,
  onEdit,
  editingId,
  onSubmitEdit,
  onCancelEdit,
  isPending,
  isLoading,
}: Props) {
  const lastIndex = messages.length - 1;
  const lastUser = lastUserIndex(messages);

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
          <p className={styles.emptyHint}>先在文档里上传资料，解析完成后提问。回答会标出引用，点开可核对原文。</p>
        </div>
      )}
      {/* 只有最后一条提问的工具栏给编辑入口；更早的轮次不开放改写 */}
      {messages.map((message, index) =>
        message.role === "user" ? (
          <UserMessage
            key={message.id}
            message={message}
            isEditing={editingId === message.id}
            onEdit={index === lastUser && !isPending && isPersistedId(message.id) ? onEdit : undefined}
            onSubmitEdit={onSubmitEdit}
            onCancelEdit={onCancelEdit}
          />
        ) : (
          <AssistantMessage
            key={message.id}
            message={message}
            onShowSources={onShowSources}
            onRegenerate={index === lastIndex && !isPending ? onRegenerate : undefined}
            onContinue={index === lastIndex && !isPending && message.stopped ? onContinue : undefined}
            isContinuing={message.id === continuingId}
          />
        ),
      )}
      <StreamingBubble scrollRef={scrollRef} followRef={followRef} isContinuing={continuingId !== null} />
    </div>
  );
}
