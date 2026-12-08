import { memo, useRef } from "react";
import { Link } from "react-router-dom";

import type { Doc } from "@/api/types";
import { cx } from "@/utils/cx";
import { formatSize } from "@/utils/format";
import { showDialog } from "@/utils/showDialog";

import { removeDocument, reprocessDocuments, toggleSelect } from "../store";
import { documentSubline, statusText, statusTone, type StatusTone } from "../utils";
import styles from "./DocumentRow.module.scss";

const TONE_CLASS: Record<StatusTone, string> = {
  processing: styles.processing,
  ready: styles.ready,
  failed: styles.failed,
};

interface Props {
  doc: Doc;
  isSelected: boolean;
  isSelecting: boolean;
  uploadPercent: number | undefined;
}

export const DocumentRow = memo(function DocumentRow({
  doc,
  isSelected,
  isSelecting,
  uploadPercent,
}: Props) {
  const isUploading = uploadPercent !== undefined;
  const isProcessing = !isUploading && doc.status !== "ready" && doc.status !== "failed";
  const percent = isUploading ? Math.max(uploadPercent, 0) : doc.progress;
  const menuRef = useRef<HTMLDetailsElement>(null);

  function closeMenu(): void {
    menuRef.current?.removeAttribute("open");
  }

  async function confirmDelete(): Promise<void> {
    closeMenu();
    const confirmed = await showDialog({
      title: "删除文档",
      description: `「${doc.name}」的切片与原始文件会一起删除，无法恢复。`,
      confirmText: "删除",
      danger: true,
    });
    if (confirmed) removeDocument(doc.id);
  }

  function reprocess(): void {
    closeMenu();
    void reprocessDocuments([doc.id]);
  }

  return (
    <li className={cx(styles.root, isSelected && styles.selected)}>
      <Link
        className={styles.hit}
        to={`/documents/${doc.id}`}
        aria-label={`打开 ${doc.name}`}
      />
      {isSelecting && (
        <input
          className={styles.check}
          type="checkbox"
          checked={isSelected}
          disabled={isUploading}
          aria-label={`选择 ${doc.name}`}
          onChange={() => toggleSelect(doc.id)}
        />
      )}
      <span className={styles.main}>
        <span className={styles.name}>{doc.name}</span>
        <span className={styles.sub}>
          {isUploading ? `上传中 ${percent}%` : documentSubline(doc)}
        </span>
      </span>
      <span className={cx(styles.status, TONE_CLASS[statusTone(doc)])}>
        <i className={styles.dot} />
        {isUploading ? "上传" : statusText(doc)}
      </span>
      <span className={styles.size}>{formatSize(doc.size_bytes)}</span>
      <details className={styles.menu} ref={menuRef}>
        <summary className={styles.menuTrigger} aria-label={`${doc.name} 的更多操作`}>
          ⋯
        </summary>
        <div className={styles.menuPanel}>
          <button className={styles.menuItem} onClick={reprocess}>
            重新处理
          </button>
          <button
            className={cx(styles.menuItem, styles.menuDanger)}
            onClick={() => void confirmDelete()}
          >
            删除
          </button>
        </div>
      </details>
      {(isUploading || isProcessing) && (
        <div className={styles.progress} aria-hidden="true">
          <span className={styles.bar} style={{ width: `${percent}%` }} />
        </div>
      )}
    </li>
  );
});

