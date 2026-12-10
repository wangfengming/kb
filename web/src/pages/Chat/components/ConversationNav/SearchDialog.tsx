import { useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";

import cx from "classnames";
import type { ConversationRow } from "@/api/types";
import { searchConversations } from "../../conversations";
import styles from "./SearchDialog.module.scss";

interface Props {
  onClose: () => void;
}

/** 一次搜索的展示状态；把结果、加载、错误、选中项合成一个状态，输入事件可以原子更新 */
interface SearchState {
  items: ConversationRow[];
  isLoading: boolean;
  hasError: boolean;
  activeIndex: number;
}

const EMPTY_SEARCH: SearchState = { items: [], isLoading: false, hasError: false, activeIndex: -1 };

/** 搜索会话：输入即查后端，命中消息内容时带回摘要 */
export function SearchDialog({ onClose }: Props) {
  const navigate = useNavigate();
  const [keyword, setKeyword] = useState("");
  const [search, setSearch] = useState<SearchState>(EMPTY_SEARCH);
  const timerRef = useRef<number | null>(null);
  const requestSeqRef = useRef(0);

  function clearScheduledSearch(): void {
    if (timerRef.current === null) return;
    clearTimeout(timerRef.current);
    timerRef.current = null;
  }

  function scheduleSearch(query: string): void {
    const requestSeq = ++requestSeqRef.current;
    // 保留上一份结果，避免每个字符都把列表闪成空白；请求期间不允许 Enter 打开旧结果。
    setSearch((current) => ({ ...current, isLoading: true, hasError: false, activeIndex: -1 }));
    timerRef.current = window.setTimeout(() => {
      timerRef.current = null;
      void searchConversations(query)
        .then((rows) => {
          if (requestSeq !== requestSeqRef.current) return;
          setSearch({
            items: rows,
            isLoading: false,
            hasError: false,
            activeIndex: rows.length ? 0 : -1,
          });
        })
        .catch(() => {
          if (requestSeq !== requestSeqRef.current) return;
          setSearch({ ...EMPTY_SEARCH, hasError: true });
        });
    }, 200);
  }

  function changeKeyword(value: string): void {
    setKeyword(value);
    clearScheduledSearch();
    const query = value.trim();
    if (!query) {
      requestSeqRef.current += 1;
      setSearch(EMPTY_SEARCH);
      return;
    }
    scheduleSearch(query);
  }

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [onClose]);

  useEffect(
    () => () => {
      requestSeqRef.current += 1;
      clearScheduledSearch();
    },
    [],
  );

  function open(row: ConversationRow): void {
    navigate(`/chat/${row.id}`);
    onClose();
  }

  function onKeyDown(event: React.KeyboardEvent<HTMLInputElement>): void {
    const { activeIndex, items } = search;
    if (event.key === "ArrowDown") {
      event.preventDefault();
      setSearch({ ...search, activeIndex: Math.min(activeIndex + 1, items.length - 1) });
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      setSearch({ ...search, activeIndex: Math.max(activeIndex - 1, 0) });
    } else if (event.key === "Enter" && activeIndex >= 0 && !search.isLoading) {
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
            onChange={(event) => changeKeyword(event.target.value)}
            onKeyDown={onKeyDown}
          />
          <button className={styles.close} aria-label="关闭搜索" onClick={onClose}>
            ×
          </button>
        </div>

        <div className={styles.results}>
          {!keyword.trim() && <p className={styles.hint}>输入关键词，搜索会话标题与消息内容。</p>}
          {keyword.trim() && search.isLoading && <p className={styles.hint}>正在搜索…</p>}
          {keyword.trim() && !search.isLoading && search.hasError && (
            <p className={styles.hint}>搜索失败，请稍后重试。</p>
          )}
          {keyword.trim() && !search.isLoading && !search.hasError && search.items.length === 0 && (
            <p className={styles.hint}>没有匹配的会话。</p>
          )}
          {search.items.map((item, index) => (
            <button
              key={item.id}
              className={cx(styles.result, index === search.activeIndex && styles.resultActive)}
              onMouseEnter={() => setSearch({ ...search, activeIndex: index })}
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
