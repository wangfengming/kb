import { memo } from "react";

import cx from "classnames";
import { Markdown } from "@/components/Markdown/Markdown";
import { Tooltip } from "@/components/Tooltip/Tooltip";
import { CopyIcon } from "@/icons/CopyIcon";
import { EditIcon } from "@/icons/EditIcon";
import { formatClock } from "@/utils/format";

import type { Message } from "../../store";
import { useCopy } from "../../useCopy";
import { MessageEditor } from "./MessageEditor";
import actions from "./MessageActions.module.scss";
import styles from "./UserMessage.module.scss";

interface Props {
  message: Message;
  /** 正在就地编辑：输入框顶掉气泡，工具栏同时收起 */
  isEditing: boolean;
  onEdit?: (messageId: string) => void;
  onSubmitEdit: (text: string) => void;
  onCancelEdit: () => void;
}

export const UserMessage = memo(function UserMessage({
  message,
  isEditing,
  onEdit,
  onSubmitEdit,
  onCancelEdit,
}: Props) {
  const { isCopied, copy } = useCopy(message.content);
  const clock = formatClock(message.createdAt);

  if (isEditing) {
    return (
      <div className={cx(styles.turn, styles.turnEditing)}>
        <MessageEditor initial={message.content} onSubmit={onSubmitEdit} onCancel={onCancelEdit} />
      </div>
    );
  }

  return (
    <div className={styles.turn}>
      {/* 轮次指示器靠这个属性在滚动容器里量位置 */}
      <article className={styles.bubble} data-turn-anchor={message.id}>
        <Markdown text={message.content} variant="user" />
      </article>
      {/* 悬停这条消息或工具栏本身才出现，键盘焦点进入同样出现 */}
      <div className={styles.toolbar}>
        {clock && (
          <time className={styles.time} dateTime={message.createdAt}>
            {clock}
          </time>
        )}
        <Tooltip label="复制提问" placement="bottom">
          <button className={cx(actions.button, isCopied && actions.done)} aria-label="复制提问" onClick={copy}>
            {isCopied ? <span className={actions.copied}>已复制</span> : <CopyIcon />}
          </button>
        </Tooltip>
        {onEdit && (
          <Tooltip label="编辑提问" placement="bottom">
            <button className={actions.button} aria-label="编辑提问" onClick={() => onEdit(message.id)}>
              <EditIcon />
            </button>
          </Tooltip>
        )}
      </div>
    </div>
  );
});
