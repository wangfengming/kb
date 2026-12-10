import { useEffect } from "react";
import type { ReactNode, RefObject } from "react";

import type { Message } from "../../store";
import { ConversationMessages } from "./ConversationMessages";
import styles from "./ConversationBody.module.scss";

/** 离底部多少像素内算「跟随新内容」，超过就是用户在往上翻 */
const FOLLOW_SLACK = 80;

interface Props {
  conversationId: string | null;
  messages: Message[];
  scrollRef: RefObject<HTMLDivElement | null>;
  followRef: RefObject<boolean>;
  isEmpty: boolean;
  messageList: (showSources: (messageId: string) => void) => ReactNode;
  footer: ReactNode;
}

/**
 * 会话正文区。消息区按会话 id 重建以重置引用面板；输入区不跟着重建，
 * 首轮回答流式期间用户已输入的下一条草稿不会因为会话 id 出现而丢失。
 */
export function ConversationBody({
  conversationId,
  messages,
  scrollRef,
  followRef,
  isEmpty,
  messageList,
  footer,
}: Props) {
  useEffect(() => {
    const node = scrollRef.current;
    if (!node) return;
    const onScroll = (): void => {
      followRef.current = node.scrollHeight - node.scrollTop - node.clientHeight < FOLLOW_SLACK;
    };
    node.addEventListener("scroll", onScroll, { passive: true });
    return () => node.removeEventListener("scroll", onScroll);
  }, [conversationId, followRef, scrollRef]);

  return (
    <div className={styles.body}>
      <ConversationMessages key={conversationId ?? "new"} messages={messages} scrollRef={scrollRef} isEmpty={isEmpty}>
        {messageList}
      </ConversationMessages>
      <div className={styles.footer}>{footer}</div>
    </div>
  );
}
