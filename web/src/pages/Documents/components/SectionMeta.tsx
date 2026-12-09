import styles from "./SectionMeta.module.scss";

interface Props {
  page: number | null;
  pageEnd: number | null;
  ocr: boolean;
}

export function SectionMeta({ page, pageEnd, ocr }: Props) {
  if (!page && !ocr) return null;
  const pageLabel = !page
    ? null
    : pageEnd && pageEnd !== page
      ? `第 ${page}–${pageEnd} 页`
      : `第 ${page} 页`;

  return (
    <p className={styles.meta}>
      {pageLabel && <span>{pageLabel}</span>}
      {ocr && <span className={styles.ocr}>含 OCR 识别文本</span>}
    </p>
  );
}
