import { memo } from "react";

import { MarkdownBody } from "./MarkdownBody";
import { rootClass, type MarkdownVariant } from "./variant";

interface Props {
  text: string;
  /** reading：文档正文，衬线、更大行高；user：提问气泡，跟随气泡字号且保留手打换行；默认用于对话回答 */
  variant?: MarkdownVariant;
}

/** 静态 markdown：一次性解析整段文本，外层容器负责样式；父级重渲染而 text 没变时不必重新解析 */
export const Markdown = memo(function Markdown({ text, variant = "chat" }: Props) {
  return (
    <div className={rootClass(variant)}>
      <MarkdownBody text={text} variant={variant} />
    </div>
  );
});
