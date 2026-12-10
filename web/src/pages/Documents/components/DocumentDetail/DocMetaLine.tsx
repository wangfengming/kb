import type { Doc } from "@/api/types";
import { formatSize } from "@/utils/format";

import { statusText, statusTone } from "../../utils";
import styles from "./DocMetaLine.module.scss";

interface Props {
  doc: Doc;
}

/** 一行元信息：状态、页数、大小、向量模型 */
export function DocMetaLine({ doc }: Props) {
  return (
    <p className={styles.meta}>
      <span className={styles[statusTone(doc)]}>
        <i className={styles.dot} />
        {statusText(doc)}
      </span>
      <span>
        {doc.page_count ? `${doc.page_count} 页` : "—"}
        {doc.ocr_pages > 0 ? `（${doc.ocr_pages} 页 OCR）` : ""}
      </span>
      <span>{formatSize(doc.size_bytes)}</span>
      {doc.embedding_model && <span>{doc.embedding_model}</span>}
    </p>
  );
}
