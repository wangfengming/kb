import type { Doc } from "@/api/types";
import { formatSize } from "@/utils/format";

import { STATUS_TEXT } from "../utils";
import styles from "./DocumentMeta.module.scss";

const ROWS: Array<{ label: string; value: (doc: Doc) => string }> = [
  { label: "状态", value: (doc) => STATUS_TEXT[doc.status] },
  { label: "类型", value: (doc) => doc.mime || "未知" },
  { label: "大小", value: (doc) => formatSize(doc.size_bytes) },
  { label: "页数", value: (doc) => (doc.page_count ? String(doc.page_count) : "—") },
  { label: "OCR 页数", value: (doc) => String(doc.ocr_pages) },
  { label: "向量模型", value: (doc) => doc.embedding_model || "—" },
  { label: "向量维度", value: (doc) => (doc.embedding_dim ? String(doc.embedding_dim) : "—") },
  { label: "创建时间", value: (doc) => new Date(doc.created_at).toLocaleString("zh-CN") },
  { label: "更新时间", value: (doc) => new Date(doc.updated_at).toLocaleString("zh-CN") },
];

export function DocumentMeta({ doc }: { doc: Doc }) {
  return (
    <dl className={styles.root}>
      {ROWS.map((row) => (
        <div key={row.label} className={styles.row}>
          <dt className={styles.label}>{row.label}</dt>
          <dd className={styles.value}>{row.value(doc)}</dd>
        </div>
      ))}
      {doc.error && (
        <div className={styles.row}>
          <dt className={styles.label}>错误</dt>
          <dd className={styles.error}>{doc.error}</dd>
        </div>
      )}
    </dl>
  );
}

