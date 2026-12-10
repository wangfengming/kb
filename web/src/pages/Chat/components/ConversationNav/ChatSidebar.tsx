import { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";

import cx from "classnames";
import { PanelIcon } from "@/icons/PanelIcon";
import { PlusIcon } from "@/icons/PlusIcon";
import { SearchIcon } from "@/icons/SearchIcon";
import { showDialog } from "@/components/Dialog";
import { groupByTime } from "../../utils";
import {
  deleteConversationById,
  refreshConversations,
  renameConversationById,
  useConversations,
} from "../../conversations";
import { ConversationMenu } from "./ConversationMenu";
import { RenameConversationDialog } from "./RenameConversationDialog";
import styles from "./ChatSidebar.module.scss";

interface Props {
  isOpen: boolean;
  onNewChat: () => void;
  onCollapse: () => void;
  onSearch: () => void;
}

interface RenameTarget {
  id: string;
  title: string;
}

export function ChatSidebar({ isOpen, onNewChat, onCollapse, onSearch }: Props) {
  const { convId } = useParams<{ convId?: string }>();
  const navigate = useNavigate();
  const { items, isLoading, error } = useConversations();
  const groups = groupByTime(items);
  const [renameTarget, setRenameTarget] = useState<RenameTarget | null>(null);
  /** 弹窗关闭时菜单项已卸载，靠这份引用找回对应行的操作按钮 */
  const renameTargetRef = useRef<RenameTarget | null>(null);
  const closeRename = useCallback(() => {
    const id = renameTargetRef.current?.id;
    renameTargetRef.current = null;
    setRenameTarget(null);
    if (id) {
      document.querySelector<HTMLElement>(`[data-conversation-menu="${id}"]`)?.focus();
    }
  }, []);

  useEffect(() => {
    void refreshConversations();
  }, []);

  async function confirmDelete(id: string, title: string): Promise<void> {
    const confirmed = await showDialog({
      title: "删除会话",
      description: `「${title}」会一并删除，无法恢复。`,
      confirmText: "删除",
      danger: true,
    });
    if (!confirmed) return;
    await deleteConversationById(id);
    if (id === convId) onNewChat();
  }

  function startRename(id: string, title: string): void {
    renameTargetRef.current = { id, title };
    setRenameTarget({ id, title });
  }

  return (
    <>
      <aside className={cx(styles.root, isOpen && styles.open)} aria-hidden={!isOpen} inert={!isOpen}>
        <div className={styles.inner}>
          <div className={styles.top}>
            <button className={styles.icon} aria-label="搜索会话" onClick={onSearch}>
              <SearchIcon />
            </button>
            <button className={styles.icon} aria-label="收起侧栏" onClick={onCollapse}>
              <PanelIcon />
            </button>
          </div>

          <button className={styles.newChat} onClick={onNewChat}>
            <PlusIcon size={14} />
            开启新对话
          </button>

          <div className={styles.scroll}>
            {error && <p className={styles.error}>{error}</p>}
            {!isLoading && items.length === 0 && <p className={styles.empty}>还没有会话，提第一个问题。</p>}
            {groups.map((group) => (
              <section key={group.label} className={styles.group}>
                <h2 className={styles.groupLabel}>{group.label}</h2>
                {group.items.map((item) => (
                  <div key={item.id} className={cx(styles.item, item.id === convId && styles.active)}>
                    <button
                      className={styles.itemTitle}
                      title={item.title}
                      onClick={() => navigate(`/chat/${item.id}`)}
                    >
                      {item.title}
                    </button>
                    <ConversationMenu id={item.id} title={item.title} onRename={startRename} onDelete={confirmDelete} />
                  </div>
                ))}
              </section>
            ))}
          </div>
        </div>
      </aside>

      {/* 弹窗放在 aside 外：侧栏收起时 aside 带 inert，弹窗会被一并禁用 */}
      {renameTarget && (
        <RenameConversationDialog
          initialTitle={renameTarget.title}
          onClose={closeRename}
          onSubmit={(title) => renameConversationById(renameTarget.id, title)}
        />
      )}
    </>
  );
}
