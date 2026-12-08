import { useEffect, useState } from "react";

import { showDialog } from "@/utils/showDialog";

import { DocumentRow } from "./components/DocumentRow";
import { UploadZone } from "./components/UploadZone";
import {
  clearSelection,
  refreshDocuments,
  reprocessDocuments,
  toggleSelectAll,
  useDocuments,
} from "./store";
import styles from "./Screen.module.scss";

export function DocumentsScreen() {
  const { items, order, selected, uploading, error, notice } = useDocuments();
  const [isSelecting, setIsSelecting] = useState(false);
  const isAllSelected = order.length > 0 && selected.length === order.length;

  useEffect(() => {
    refreshDocuments();
    const onVisible = () => {
      if (document.visibilityState === "visible") refreshDocuments();
    };
    document.addEventListener("visibilitychange", onVisible);
    return () => document.removeEventListener("visibilitychange", onVisible);
  }, []);

  function toggleSelecting(): void {
    if (isSelecting) clearSelection();
    setIsSelecting(!isSelecting);
  }

  async function confirmReprocess(): Promise<void> {
    const confirmed = await showDialog({
      title: `重新处理 ${selected.length} 个文档`,
      description: "会重新解析并覆盖现有切片，原向量不再保留。",
      confirmText: "开始处理",
    });
    if (confirmed) await reprocessDocuments(selected);
  }

  return (
    <section className={styles.root}>
      <header className={styles.head}>
        <h1 className={styles.title}>文档</h1>
        <span className={styles.count}>{order.length} 篇</span>
        <div className={styles.actions}>
          {isSelecting && (
            <>
              <label className={styles.selectAll}>
                <input type="checkbox" checked={isAllSelected} onChange={toggleSelectAll} />
                全选
              </label>
              <button
                className={styles.reprocess}
                disabled={selected.length === 0}
                onClick={() => void confirmReprocess()}
              >
                重新处理{selected.length > 0 ? ` ${selected.length}` : ""}
              </button>
            </>
          )}
          <button className={styles.select} onClick={toggleSelecting}>
            {isSelecting ? "完成" : "选择"}
          </button>
        </div>
      </header>

      <UploadZone />

      <div className={styles.messages}>
        {error && (
          <p className={styles.error} role="alert">
            {error}
          </p>
        )}
        <p className={styles.notice} role="status" aria-live="polite">
          {notice}
        </p>
      </div>

      <div className={styles.ledger}>
        <ul className={styles.list}>
          {order.map((id) => {
            const doc = items[id];
            return doc ? (
              <DocumentRow
                key={id}
                doc={doc}
                isSelected={selected.includes(id)}
                isSelecting={isSelecting}
                uploadPercent={uploading[id]}
              />
            ) : null;
          })}
        </ul>
        {order.length === 0 && (
          <p className={styles.empty}>
            还没有文档。上传后会异步解析，解析完成即可提问。
          </p>
        )}
      </div>
    </section>
  );
}

