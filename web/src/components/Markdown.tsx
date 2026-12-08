import { memo } from "react";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";

import { cx } from "@/utils/cx";

import styles from "./Markdown.module.scss";

interface Props {
  text: string;
  /** reading：文档正文，衬线、更大行高；默认用于对话回答 */
  variant?: "chat" | "reading";
}

/** 链接一律新开窗口；站内锚点也用 <a>，交给浏览器 */
const COMPONENTS: Components = {
  a: ({ href, children }) => (
    <a href={href} target="_blank" rel="noreferrer">
      {children}
    </a>
  ),
  table: ({ children }) => (
    <div className={styles.tableWrap}>
      <table>{children}</table>
    </div>
  ),
};

/**
 * 统一的 markdown 渲染。
 *
 * 不开 rehype-raw：模型输出里的 HTML 一律当文本，避免注入，也就不需要 DOMPurify。
 */
export const Markdown = memo(function Markdown({ text, variant = "chat" }: Props) {
  return (
    <div className={cx(styles.root, variant === "reading" && styles.reading)}>
      <ReactMarkdown remarkPlugins={[remarkGfm]} components={COMPONENTS}>
        {text}
      </ReactMarkdown>
    </div>
  );
});

