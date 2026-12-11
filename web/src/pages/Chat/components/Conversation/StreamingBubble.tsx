import { useEffect, useMemo, type RefObject } from "react";

import { Markdown } from "@/components/Markdown/Markdown";
import { splitStream } from "@/utils/streamMarkdown";

import { ROUTE_LABEL, hasTextSelection } from "../../utils";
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
  const { active, text, meta, trace } = useStream();
  const { stable, tail } = useMemo(() => splitStream(text), [text]);

  useEffect(() => {
    const node = scrollRef.current;
    if (!node || !followRef.current || hasTextSelection()) return;
    node.scrollTo({ top: node.scrollHeight, behavior: "smooth" });
  }, [text, scrollRef, followRef]);

  if (!active || isContinuing) return null;

  return (
    <article className={styles.root}>
      {trace && <Trace steps={trace.steps} isStreaming />}
      {meta && (
        <span className={styles.route}>
          {ROUTE_LABEL[meta.route]}
          {meta.degraded ? "（已降级）" : ""}
        </span>
      )}
      <Markdown text={stable} />
      <p className={styles.tail}>
        {tail}
        <span className={styles.cursor} aria-hidden="true" />
      </p>
    </article>
  );
}
