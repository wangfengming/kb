import type { HighlightPart } from "../../utils";

import styles from "./Highlighted.module.scss";

interface Props {
  parts: HighlightPart[];
}

/** 只把切片渲染成文本与 mark，不注入 HTML：命中文本来自用户会话，不能当标记解析 */
export function Highlighted({ parts }: Props) {
  return (
    <>
      {parts.map((part, index) =>
        part.hit ? (
          <mark key={index} className={styles.hit}>
            {part.text}
          </mark>
        ) : (
          <span key={index}>{part.text}</span>
        ),
      )}
    </>
  );
}
