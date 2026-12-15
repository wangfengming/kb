import { useEffect, useMemo, type RefObject } from "react";

import { MarkdownStream } from "@/components/Markdown/MarkdownStream";
import { splitStream, splitTail } from "@/utils/streamMarkdown";

import { hasTextSelection } from "../../utils";
import { useStream } from "../../stream";
import { Trace } from "../Trace/Trace";
import styles from "./StreamingBubble.module.scss";

interface Props {
  scrollRef: RefObject<HTMLDivElement | null>;
  /** 用户是否停在底部；滚上去看历史时不再把视图拽回来 */
  followRef: RefObject<boolean>;
  /** 续写直接长在已有气泡里，这里不能再画一个 */
  isContinuing: boolean;
}

export function StreamingBubble({ scrollRef, followRef, isContinuing }: Props) {
  const { active, text, trace } = useStream();
  const { blocks, head, line } = useMemo(() => {
    const chunks = splitStream(text);
    return { blocks: chunks.blocks, ...splitTail(chunks.rest, chunks.isRestInFence) };
  }, [text]);

  useEffect(() => {
    const node = scrollRef.current;
    if (!node || !followRef.current || hasTextSelection()) return;
    node.scrollTo({ top: node.scrollHeight, behavior: "smooth" });
  }, [text, scrollRef, followRef]);

  if (!active || isContinuing) return null;

  return (
    <article className={styles.root}>
      {trace && <Trace steps={trace.steps} isStreaming />}
      <MarkdownStream blocks={blocks} pending={head} />
      <p className={styles.tail}>
        {line}
        <span className={styles.cursor} aria-hidden="true" />
      </p>
    </article>
  );
}
