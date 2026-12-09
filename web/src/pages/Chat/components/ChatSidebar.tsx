import { useEffect } from "react";
import { useNavigate, useParams } from "react-router-dom";

import { deleteConversationById, refreshConversations, useConversations } from "../conversations";
import { groupByTime } from "../utils";
import { PanelIcon } from "@/icons/PanelIcon";
import { PlusIcon } from "@/icons/PlusIcon";
import { SearchIcon } from "@/icons/SearchIcon";
import cx from "classnames";
import { showDialog } from "@/utils/showDialog";
import styles from "./ChatSidebar.module.scss";

interface Props {
  isOpen: boolean;
  onNewChat: () => void;
  onCollapse: () => void;
  onSearch: () => void;
}

export function ChatSidebar({ isOpen, onNewChat, onCollapse, onSearch }: Props) {
  const { convId } = useParams<{ convId?: string }>();
  const navigate = useNavigate();
  const { items, isLoading, error } = useConversations();
  const groups = groupByTime(items);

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

  return (
    <aside
      className={cx(styles.root, isOpen && styles.open)}
      aria-hidden={!isOpen}
      inert={!isOpen}
    >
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
          {!isLoading && items.length === 0 && (
            <p className={styles.empty}>还没有会话，提第一个问题。</p>
          )}
          {groups.map((group) => (
            <section key={group.label} className={styles.group}>
              <h2 className={styles.groupLabel}>{group.label}</h2>
              {group.items.map((item) => (
                <div
                  key={item.id}
                  className={cx(styles.item, item.id === convId && styles.active)}
                >
                  <button
                    className={styles.itemTitle}
                    title={item.title}
                    onClick={() => navigate(`/chat/${item.id}`)}
                  >
                    {item.title}
                  </button>
                  <button
                    className={styles.itemRemove}
                    aria-label={`删除会话 ${item.title}`}
                    onClick={() => void confirmDelete(item.id, item.title)}
                  >
                    ×
                  </button>
                </div>
              ))}
            </section>
          ))}
        </div>
      </div>
    </aside>
  );
}
