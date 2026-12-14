import { Link, useLocation } from "react-router-dom";

import type { Source } from "@/api/types";

import styles from "./SourceCard.module.scss";

interface Props {
  source: Source;
}

export function SourceCard({ source }: Props) {
  const isWeb = source.source_type === "web";
  const location = useLocation();
  const docId = source.source_type === "document" ? source.doc_id : undefined;

  const body = (
    <>
      <span className={styles.name}>{isWeb ? source.title : source.doc_name}</span>
      {isWeb ? (
        source.url && (
          <a className={styles.link} href={source.url} target="_blank" rel="noreferrer">
            {source.url}
          </a>
        )
      ) : (
        <div className={styles.meta}>
          {source.page && <span>第 {source.page} 页</span>}
          {source.heading_path && <span className={styles.path}>{source.heading_path}</span>}
          {typeof source.score === "number" && <span>相关度 {source.score}</span>}
        </div>
      )}
      <p className={styles.snippet}>{source.snippet}</p>
    </>
  );

  return (
    <li className={styles.card}>
      <span className={styles.index}>{source.index}</span>
      {docId ? (
        <Link
          className={styles.body}
          to={`/documents/${docId}`}
          state={{ returnTo: location.pathname, returnLabel: "返回对话" }}
          aria-label={`打开 ${source.doc_name ?? "文档"}`}
        >
          {body}
        </Link>
      ) : (
        <div className={styles.body}>{body}</div>
      )}
    </li>
  );
}
