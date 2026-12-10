import type { Source } from "@/api/types";

import styles from "./SourceCard.module.scss";

interface Props {
  source: Source;
}

export function SourceCard({ source }: Props) {
  const isWeb = source.source_type === "web";

  return (
    <li className={styles.card}>
      <span className={styles.index}>{source.index}</span>
      <div className={styles.body}>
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
      </div>
    </li>
  );
}
