import type { Source } from "@/api/types";

import { SourceCard } from "./SourceCard";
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

