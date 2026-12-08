import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";

import { searchConversations } from "../conversations";
import type { ConversationRow } from "@/api/types";
import { cx } from "@/utils/cx";
import styles from "./SearchDialog.module.scss";

interface Props {
  onClose: () => void;
}

/** 搜索会话：输入即查后端，命中消息内容时带回摘要 */
export function SearchDialog({ onClose }: Props) {
  const navigate = useNavigate();
  const [keyword, setKeyword] = useState("");
  const [items, setItems] = useState<ConversationRow[]>([]);
  const [isLoading, setIsLoading] = useState(false);
  const [hasError, setHasError] = useState(false);
  const [activeIndex, setActiveIndex] = useState(-1);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [onClose]);

  useEffect(() => {
    const trimmed = keyword.trim();
    if (!trimmed) {
      setItems([]);
      setActiveIndex(-1);
      setHasError(false);
      return;
    }
    let cancelled = false;
    const timer = window.setTimeout(() => {
      setIsLoading(true);
      setHasError(false);
      void searchConversations(trimmed)
        .then((rows) => {
          if (cancelled) return;
          setItems(rows);
          setActiveIndex(rows.length ? 0 : -1);
        })
        .catch(() => {
          if (cancelled) return;
          setItems([]);
          setActiveIndex(-1);
          setHasError(true);
        })
        .finally(() => {
          if (!cancelled) setIsLoading(false);
        });
    }, 200);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [keyword]);

  function open(row: ConversationRow): void {
    navigate(`/chat/${row.id}`);
    onClose();
  }

  function onKeyDown(event: React.KeyboardEvent<HTMLInputElement>): void {
    if (event.key === "ArrowDown") {
      event.preventDefault();
      setActiveIndex((index) => Math.min(index + 1, items.length - 1));
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      setActiveIndex((index) => Math.max(index - 1, 0));
    } else if (event.key === "Enter" && activeIndex >= 0) {
      event.preventDefault();
      open(items[activeIndex]);
    }
  }

  return (
    <div className={styles.mask} onMouseDown={onClose}>
      <div className={styles.panel} onMouseDown={(event) => event.stopPropagation()}>
        <div className={styles.inputRow}>
          <span className={styles.icon} aria-hidden="true">
            <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5">
              <circle cx="7" cy="7" r="4.6" />
              <path d="m10.6 10.6 3 3" strokeLinecap="round" />
            </svg>
          </span>
          <input
            autoFocus
            className={styles.input}
            placeholder="搜索会话"
            value={keyword}
            onChange={(event) => setKeyword(event.target.value)}
            onKeyDown={onKeyDown}
          />
          <button className={styles.close} aria-label="关闭搜索" onClick={onClose}>
            ×
          </button>
        </div>

        <div className={styles.results}>
          {!keyword.trim() && <p className={styles.hint}>输入关键词，搜索会话标题与消息内容。</p>}
          {keyword.trim() && !isLoading && hasError && (
            <p className={styles.hint}>搜索失败，请稍后重试。</p>
          )}
          {keyword.trim() && !isLoading && !hasError && items.length === 0 && (
            <p className={styles.hint}>没有匹配的会话。</p>
          )}
          {items.map((item, index) => (
            <button
              key={item.id}
              className={cx(styles.result, index === activeIndex && styles.resultActive)}
              onMouseEnter={() => setActiveIndex(index)}
              onClick={() => open(item)}
            >
              <span className={styles.avatar} aria-hidden="true">
                <svg width="15" height="15" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.3">
                  <path d="M2.6 4.4a1.8 1.8 0 0 1 1.8-1.8h7.2a1.8 1.8 0 0 1 1.8 1.8v5a1.8 1.8 0 0 1-1.8 1.8H7l-3 2.4v-2.4h-.6a.8.8 0 0 1-.8-.8Z" />
                </svg>
              </span>
              <span className={styles.body}>
                <span className={styles.titleRow}>
                  <span className={styles.title}>{item.title}</span>
                  <time className={styles.date}>{formatDate(item.last_active_at)}</time>
                </span>
                {item.snippet && <span className={styles.snippet}>{item.snippet}</span>}
              </span>
            </button>
          ))}
        </div>
      </div>
    </div>
  );
}

function formatDate(value: string): string {
  const date = new Date(value);
  return `${date.getMonth() + 1}月${date.getDate()}日`;
}

