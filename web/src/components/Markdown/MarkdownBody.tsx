import { memo } from "react";

import ReactMarkdown, { type Components, type Options } from "react-markdown";
import remarkBreaks from "remark-breaks";
import remarkGfm from "remark-gfm";

import styles from "./Markdown.module.scss";
import type { MarkdownVariant } from "./variant";

interface Props {
  text: string;
  variant?: MarkdownVariant;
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
 * 一段 markdown 的渲染结果，不带外层容器：容器由调用方给，
 * 流式渲染才能把多块放进同一个容器里，DOM 结构才和整体解析一致。
 *
 * memo 的理由：已闭合的块内容不会再变，父级每批 token 重渲染时不该重新解析。
 *
 * 不开 rehype-raw：模型输出与用户输入里的 HTML 一律当文本，避免注入，也就不需要 DOMPurify。
 */
export const MarkdownBody = memo(function MarkdownBody({ text, variant = "chat" }: Props) {
  return (
    <ReactMarkdown remarkPlugins={variant === "user" ? HARD_BREAK_PLUGINS : SOFT_BREAK_PLUGINS} components={COMPONENTS}>
      {text}
    </ReactMarkdown>
  );
});
