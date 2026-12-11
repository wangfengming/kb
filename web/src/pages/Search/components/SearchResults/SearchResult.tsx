import { memo } from "react";
import { Link } from "react-router-dom";

import { excerpt, highlightSegments, type SearchGroup } from "../../utils";
import styles from "./SearchResult.module.scss";

interface Props {
  group: SearchGroup;
  terms: string[];
  reranked: boolean;
  /** 返回时回到的检索页地址，带 query */
  returnTo: string;
}

/** 结果卡包 memo：输入框每次按键只该重渲染页面，不该重渲染整列结果 */
export const SearchResult = memo(function SearchResult({ group, terms, reranked, returnTo }: Props) {
  return (
    <li className={styles.root}>
      <Link
        className={styles.hit}
        to={`/documents/${group.doc_id}`}
        state={{ returnTo }}
        aria-label={`打开 ${group.doc_name}`}
      />
      <div className={styles.head}>
        <span className={styles.name}>{group.doc_name}</span>
        {group.hits.length > 1 && <span className={styles.count}>{group.hits.length} 段命中</span>}
      </div>
      <div className={styles.snippets}>
        {group.hits.map((hit) => {
          const segments = highlightSegments(excerpt(hit.text, terms), terms);
          return (
            <div key={hit.chunk_id} className={styles.snippetBlock}>
              <div className={styles.meta}>
                {hit.page && <span>第 {hit.page} 页</span>}
                {hit.heading_path && (
                  <span className={styles.path} title={hit.heading_path}>
                    {hit.heading_path}
                  </span>
                )}
                {reranked
                  ? hit.score > 0 && <span>重排分 {hit.score.toFixed(3)}</span>
                  : hit.similarity > 0 && <span>相似度 {hit.similarity.toFixed(2)}</span>}
              </div>
              <p className={styles.snippet}>
                {segments.map((segment) =>
                  segment.isMatch ? (
                    <mark key={segment.start} className={styles.mark}>
                      {segment.text}
                    </mark>
                  ) : (
                    segment.text
                  ),
                )}
              </p>
            </div>
          );
        })}
      </div>
    </li>
  );
});
