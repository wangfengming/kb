import { Markdown } from "@/components/Markdown/Markdown";

import { shortHeading, type DocSection } from "../../utils";
import styles from "./DocumentBody.module.scss";
import { SectionMeta } from "./SectionMeta";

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
