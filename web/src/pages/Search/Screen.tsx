import { useEffect, useMemo, useRef, useState } from "react";
import type { FormEvent } from "react";
import { useSearchParams } from "react-router-dom";

import cx from "classnames";

import { SearchResult } from "./components/SearchResults/SearchResult";
import { ensureSearch, readScrollTop, rememberScroll, runSearch, useSearch } from "./store";
import { groupHits } from "./utils";
import styles from "./Screen.module.scss";

const HINT = "直接检索文档切片：ES 关键词与 pgvector 向量并行召回，RRF 融合后按需 rerank，不经过对话。";

function emptyTextFor(hasQuery: boolean, isWaiting: boolean, error: string | null, summary: string): string {
  if (isWaiting) return "正在检索…";
  if (!hasQuery) return "输入关键词开始检索。";
  if (error) return "检索失败";
  return summary || "没有命中";
}

export function SearchScreen() {
  const [params, setParams] = useSearchParams();
  const urlQuery = params.get("q")?.trim() ?? "";
  const { query, terms, hits, summary, reranked, error, isLoading } = useSearch();
  const [editedQuery, setEditedQuery] = useState<string | null>(null);
  const resultsRef = useRef<HTMLDivElement>(null);
  const hasRestored = useRef(false);
  // 用户没改过就跟随地址里的 q；这样浏览器前进后退也能同步，不用在 effect 里 setState
  const draft = editedQuery ?? urlQuery;

  useEffect(() => {
    if (urlQuery) ensureSearch(urlQuery);
  }, [urlQuery]);

  const isCurrent = query === urlQuery;
  const rows = isCurrent ? hits : [];
  // hits 引用稳定时复用分组结果，输入框每次按键才不会让 memo 的结果卡全部重渲染
  const groups = useMemo(() => (isCurrent ? groupHits(hits) : []), [hits, isCurrent]);
  const isWaiting = Boolean(urlQuery) && (isLoading || !isCurrent);
  const visibleError = isCurrent ? error : null;
  const status = visibleError ?? (isWaiting ? "检索中…" : rows.length > 0 ? summary : "");
  const returnTo = urlQuery ? `/search?${new URLSearchParams({ q: urlQuery })}` : "/search";

  // 从文档详情返回时页面会重建；结果来自 store 缓存，滚动位置按同一次结果恢复
  useEffect(() => {
    const node = resultsRef.current;
    if (!node || groups.length === 0) return;
    node.scrollTop = hasRestored.current ? 0 : readScrollTop();
    hasRestored.current = true;
  }, [groups.length]);

  function submit(event: FormEvent<HTMLFormElement>): void {
    event.preventDefault();
    const next = draft.trim();
    if (!next) return;
    setEditedQuery(null);
    setParams({ q: next }, { replace: true });
    void runSearch(next);
  }

  const emptyText = emptyTextFor(Boolean(urlQuery), isWaiting, visibleError, summary);

  return (
    <section className={styles.root}>
      <header className={styles.head}>
        <h1 className={styles.title}>检索</h1>
        {groups.length > 0 && <span className={styles.count}>{groups.length} 篇</span>}
      </header>

      <p className={styles.hint}>{HINT}</p>

      <form className={styles.form} role="search" onSubmit={submit}>
        <input
          className={styles.input}
          value={draft}
          maxLength={200}
          placeholder="输入关键词，例如：差旅住宿标准"
          aria-label="检索词"
          autoFocus
          onChange={(event) => setEditedQuery(event.target.value)}
        />
        <button className={styles.submit} type="submit" disabled={!draft.trim() || isWaiting}>
          {isWaiting ? "检索中…" : "检索"}
        </button>
      </form>

      <p className={cx(styles.status, visibleError && styles.error)} role="status" aria-live="polite">
        {status}
      </p>

      <div
        className={styles.results}
        ref={resultsRef}
        onScroll={(event) => rememberScroll(event.currentTarget.scrollTop)}
      >
        {groups.length > 0 ? (
          <ol className={styles.list}>
            {groups.map((group) => (
              <SearchResult key={group.doc_id} group={group} terms={terms} reranked={reranked} returnTo={returnTo} />
            ))}
          </ol>
        ) : (
          <p className={styles.empty}>{emptyText}</p>
        )}
      </div>
    </section>
  );
}
