import { useEffect } from "react";
import { useNavigate, useParams } from "react-router-dom";

import { deleteConversationById, refreshConversations, useConversations } from "../conversations";
import { groupByTime } from "../utils";
import { cx } from "@/utils/cx";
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
          <PlusIcon />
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

function SearchIcon() {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
      <circle cx="7" cy="7" r="4.6" />
      <path d="m10.6 10.6 3 3" strokeLinecap="round" />
    </svg>
  );
}

function PanelIcon() {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" aria-hidden="true">
      <rect x="2" y="3" width="12" height="10" rx="2" />
      <path d="M6.2 3v10" />
    </svg>
  );
}

function PlusIcon() {
  return (
    <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" aria-hidden="true">
      <path d="M8 3.4v9.2M3.4 8h9.2" />
    </svg>
  );
}

