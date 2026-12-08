import { Markdown } from "@/components/Markdown";

import { shortHeading, type DocSection } from "../utils";
import styles from "./DocumentBody.module.scss";

interface Props {
  sections: DocSection[];
  hasMore: boolean;
  isLoadingMore: boolean;
  onLoadMore: () => void;
}

export function DocumentBody({ sections, hasMore, isLoadingMore, onLoadMore }: Props) {
  if (!sections.length) {
    return <p className={styles.empty}>还没有正文，可能仍在解析。</p>;
  }

  return (
    <article className={styles.root}>
      {sections.map((section, index) => (
        <section key={`${index}-${section.path}`} className={styles.section}>
          {section.path && (
            <h2 className={styles.heading} title={section.path}>
              {shortHeading(section.path)}
            </h2>
          )}
          <SectionMeta page={section.page} pageEnd={section.pageEnd} ocr={section.ocr} />
          {section.blocks.map((block, blockIndex) => (
            <Markdown key={blockIndex} text={block.text} />
          ))}
        </section>
      ))}
      {hasMore && (
        <button className={styles.more} disabled={isLoadingMore} onClick={onLoadMore}>
          {isLoadingMore ? "加载中…" : "加载更多"}
        </button>
      )}
    </article>
  );
}

function SectionMeta({
  page,
  pageEnd,
  ocr,
}: {
  page: number | null;
  pageEnd: number | null;
  ocr: boolean;
}) {
  if (!page && !ocr) return null;
  const pageLabel = !page ? null : pageEnd && pageEnd !== page ? `第 ${page}–${pageEnd} 页` : `第 ${page} 页`;
  return (
    <p className={styles.meta}>
      {pageLabel && <span>{pageLabel}</span>}
      {ocr && <span className={styles.ocr}>含 OCR 识别文本</span>}
    </p>
  );
}

