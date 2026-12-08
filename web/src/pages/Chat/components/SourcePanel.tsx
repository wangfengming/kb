import type { Source } from "@/api/types";

import styles from "./SourcePanel.module.scss";

interface Props {
  sources: Source[];
  onClose: () => void;
}

export function SourcePanel({ sources, onClose }: Props) {
  return (
    <>
      <div className={styles.backdrop} onClick={onClose} aria-hidden="true" />
      <aside className={styles.root}>
        <div className={styles.head}>
          <h2 className={styles.title}>引用</h2>
          <button className={styles.close} aria-label="关闭引用" onClick={onClose}>
            ×
          </button>
        </div>
        {sources.length === 0 ? (
          <p className={styles.empty}>这一轮没有引用资料。</p>
        ) : (
          <ol className={styles.list}>
            {sources.map((source) => (
              <SourceCard key={`${source.source_type}-${source.index}`} source={source} />
            ))}
          </ol>
        )}
      </aside>
    </>
  );
}

function SourceCard({ source }: { source: Source }) {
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

