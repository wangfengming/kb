import { memo } from "react";
import ReactMarkdown, { type Components, type Options } from "react-markdown";
import remarkBreaks from "remark-breaks";
import remarkGfm from "remark-gfm";

import cx from "classnames";

import styles from "./Markdown.module.scss";

interface Props {
  text: string;
  /** reading：文档正文，衬线、更大行高；user：提问气泡，跟随气泡字号且保留手打换行；默认用于对话回答 */
  variant?: "chat" | "reading" | "user";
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

/** 回答与文档：单换行按 markdown 折叠成空格（软换行） */
const SOFT_BREAK_PLUGINS: Options["remarkPlugins"] = [remarkGfm];
/** 提问是用户手打的：单换行保留成硬换行，Shift+Enter 换的行不能退化成空格 */
const HARD_BREAK_PLUGINS: Options["remarkPlugins"] = [remarkGfm, remarkBreaks];

/**
 * 统一的 markdown 渲染。
 *
 * 不开 rehype-raw：模型输出与用户输入里的 HTML 一律当文本，避免注入，也就不需要 DOMPurify。
 */
export const Markdown = memo(function Markdown({ text, variant = "chat" }: Props) {
  return (
    <div className={cx(styles.root, variant === "reading" && styles.reading, variant === "user" && styles.user)}>
      <ReactMarkdown
        remarkPlugins={variant === "user" ? HARD_BREAK_PLUGINS : SOFT_BREAK_PLUGINS}
        components={COMPONENTS}
      >
        {text}
      </ReactMarkdown>
    </div>
  );
});
