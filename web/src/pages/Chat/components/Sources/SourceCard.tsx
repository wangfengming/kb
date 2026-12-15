import { useState } from "react";

import cx from "classnames";
import { Link, useLocation } from "react-router-dom";

import type { Source } from "@/api/types";

import styles from "./SourceCard.module.scss";

interface Props {
  source: Source;
}

/**
 * 引用条目。
 *
 * 只有标题可跳转：文档进详情页核对原文，网页打开原站。正文不承担跳转，
 * 默认按三行截断，点击展开完整切片——想读完一段时不该被带去另一个页面。
 */
export function SourceCard({ source }: Props) {
  const [expanded, setExpanded] = useState(false);
  const isWeb = source.source_type === "web";
  const location = useLocation();
  const docId = source.source_type === "document" ? source.doc_id : undefined;
  const title = isWeb ? (source.title ?? "网页") : (source.doc_name ?? "文档");

  return (
    <li className={styles.card}>
      <span className={styles.index}>{source.index}</span>
      <div className={styles.body}>
        {docId ? (
          <Link
            className={styles.name}
            to={`/documents/${docId}`}
            state={{ returnTo: location.pathname, returnLabel: "返回对话" }}
            aria-label={`打开 ${title}`}
          >
            {title}
          </Link>
        ) : isWeb && source.url ? (
          <a className={styles.name} href={source.url} target="_blank" rel="noreferrer">
            {title}
          </a>
        ) : (
          <span className={styles.name}>{title}</span>
        )}
        {isWeb ? (
          source.url && <span className={styles.url}>{source.url}</span>
        ) : (
          <div className={styles.meta}>
            {source.page && <span>第 {source.page} 页</span>}
            {source.heading_path && <span className={styles.path}>{source.heading_path}</span>}
            {typeof source.score === "number" && <span>相关度 {source.score}</span>}
          </div>
        )}
        {source.snippet && (
          <button
            type="button"
            className={cx(styles.snippet, expanded && styles.expanded)}
            aria-expanded={expanded}
            onClick={() => setExpanded((open) => !open)}
          >
            {source.snippet}
          </button>
        )}
      </div>
    </li>
  );
}
