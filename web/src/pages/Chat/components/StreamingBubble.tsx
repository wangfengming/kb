import { useEffect, useMemo, type RefObject } from "react";

import { Markdown } from "@/components/Markdown";
import { splitStream } from "@/utils/streamMarkdown";

import { ROUTE_LABEL } from "../utils";
import { useStream } from "../stream";
import { Trace } from "./Trace";
import styles from "./StreamingBubble.module.scss";

interface Props {
  scrollRef: RefObject<HTMLDivElement | null>;
}

export function StreamingBubble({ scrollRef }: Props) {
  const { active, text, meta, trace } = useStream();
  const { stable, tail } = useMemo(() => splitStream(text), [text]);

  useEffect(() => {
    scrollRef.current?.scrollTo({ top: scrollRef.current.scrollHeight, behavior: "smooth" });
  }, [text, scrollRef]);

  if (!active) return null;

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

