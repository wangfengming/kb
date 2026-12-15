import cx from "classnames";

import styles from "./Markdown.module.scss";

/** chat：对话回答；reading：文档正文；user：提问气泡 */
export type MarkdownVariant = "chat" | "reading" | "user";

/** 正文容器类名。静态与流式两条渲染路径共用，避免样式各写一份后走偏 */
export function rootClass(variant: MarkdownVariant): string {
  return cx(styles.root, variant === "reading" && styles.reading, variant === "user" && styles.user);
}
