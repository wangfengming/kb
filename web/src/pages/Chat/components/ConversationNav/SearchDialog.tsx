import { useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";

import cx from "classnames";
import type { ConversationRow, SearchScope } from "@/api/types";
import { ChatIcon } from "@/icons/ChatIcon";
import { searchConversations } from "../../conversations";
import { readSearchScope, storeSearchScope } from "../../searchScope";
import { searchTerms, splitByMarks, splitByTerms } from "../../utils";
import { Highlighted } from "./Highlighted";
import styles from "./SearchDialog.module.scss";

interface Props {
  onClose: () => void;
}

/** 一次搜索的展示状态；把结果、加载、错误、选中项合成一个状态，输入事件可以原子更新 */
interface SearchState {
  items: ConversationRow[];
  /** 产生这批结果的检索词：标题高亮必须跟结果走，不能跟输入框走 */
  terms: string[];
  isLoading: boolean;
  hasError: boolean;
  activeIndex: number;
}

const EMPTY_SEARCH: SearchState = {
  items: [],
  terms: [],
  isLoading: false,
  hasError: false,
  activeIndex: -1,
};

const SCOPES: { value: SearchScope; label: string }[] = [
  { value: "title", label: "仅标题" },
  { value: "title_and_content", label: "含内容" },
];

const HINTS: Record<SearchScope, string> = {
  title: "输入关键词，搜索会话标题。",
  title_and_content: "输入关键词，同时搜索标题与对话内容。",
};

/** 搜索会话：输入即查后端；范围可切「仅标题 / 含内容」，内容命中带回片段 */
export function SearchDialog({ onClose }: Props) {
  const navigate = useNavigate();
  const [keyword, setKeyword] = useState("");
  const [scope, setScope] = useState<SearchScope>(() => readSearchScope());
  const [search, setSearch] = useState<SearchState>(EMPTY_SEARCH);
  const timerRef = useRef<number | null>(null);
  const requestSeqRef = useRef(0);
  const scopeRefs = useRef<Record<SearchScope, HTMLButtonElement | null>>({
    title: null,
    title_and_content: null,
  });

  function clearScheduledSearch(): void {
    if (timerRef.current === null) return;
    clearTimeout(timerRef.current);
    timerRef.current = null;
  }

  function scheduleSearch(query: string, nextScope: SearchScope): void {
    const requestSeq = ++requestSeqRef.current;
    // 保留上一份结果，避免每个字符都把列表闪成空白
    setSearch((current) => ({ ...current, isLoading: true, hasError: false, activeIndex: -1 }));
    timerRef.current = window.setTimeout(() => {
      timerRef.current = null;
      void searchConversations(query, nextScope)
        .then((rows) => {
          if (requestSeq !== requestSeqRef.current) return;
          setSearch({
            items: rows,
            terms: searchTerms(query),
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
    scheduleSearch(query, scope);
  }

  /** 换范围立刻用当前关键词重查：切了选项却要重新输入一遍才算数，不像话 */
  function changeScope(next: SearchScope): void {
    if (next === scope) return;
    setScope(next);
    storeSearchScope(next);
    clearScheduledSearch();
    const query = keyword.trim();
    // 范围变了，旧结果与旧片段全部作废：不能拿「含内容」的行去显示「仅标题」的结果
    setSearch(EMPTY_SEARCH);
    if (!query) {
      requestSeqRef.current += 1;
      return;
    }
    scheduleSearch(query, next);
  }

  /** 左右方向键在两个范围间切换，符合单选组的键盘习惯 */
  function onScopeKeyDown(event: React.KeyboardEvent<HTMLDivElement>): void {
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    event.preventDefault();
    const next: SearchScope = scope === "title" ? "title_and_content" : "title";
    changeScope(next);
    scopeRefs.current[next]?.focus();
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
    }
  }

  // 片段用后端 ES 给的标记：标题高亮用与结果一起存下的检索词，都不注入 HTML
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
          <div className={styles.scope} role="radiogroup" aria-label="搜索范围" onKeyDown={onScopeKeyDown}>
            {SCOPES.map((option) => {
              const isCurrent = option.value === scope;
              return (
                <button
                  key={option.value}
                  ref={(node) => {
                    scopeRefs.current[option.value] = node;
                  }}
                  type="button"
                  role="radio"
                  aria-checked={isCurrent}
                  tabIndex={isCurrent ? 0 : -1}
                  className={cx(styles.scopeItem, isCurrent && styles.scopeItemOn)}
                  onClick={() => changeScope(option.value)}
                >
                  {option.label}
                </button>
              );
            })}
          </div>
          <button className={styles.close} aria-label="关闭搜索" onClick={onClose}>
            ×
          </button>
        </div>

        <div className={styles.results}>
          {!keyword.trim() && <p className={styles.hint}>{HINTS[scope]}</p>}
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
                <ChatIcon />
              </span>
              <span className={styles.body}>
                <span className={styles.titleRow}>
                  <span className={styles.title}>
                    <Highlighted parts={splitByTerms(item.title, search.terms)} />
                  </span>
                  <time className={styles.date}>{formatDate(item.last_active_at)}</time>
                </span>
                {item.snippet && (
                  <span className={styles.snippet}>
                    <Highlighted parts={splitByMarks(item.snippet)} />
                  </span>
                )}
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
