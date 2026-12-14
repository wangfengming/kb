import { useEffect, useRef, useState } from "react";

import cx from "classnames";
import type { ChatStep } from "@/api/types";
import { ChevronIcon } from "@/icons/ChevronIcon";
import { SparkIcon } from "@/icons/SparkIcon";
import { ToolIcon } from "@/icons/ToolIcon";
import { formatDuration } from "@/utils/format";

import styles from "./Trace.module.scss";

interface Props {
  steps: ChatStep[];
  isStreaming?: boolean;
}

/**
 * 思考与工具轨迹。
 *
 * 默认全部收起：这些是过程信息，回答本身才是结果。每条都可以单独展开看详情，
 * 详情里放的是真实数据（改写结果、命中数、链接标题），不编造内容。
 */
export function Trace({ steps, isStreaming = false }: Props) {
  const [isOpen, setIsOpen] = useState(false);
  const [openSteps, setOpenSteps] = useState<Set<number>>(() => new Set());
  const [elapsed, setElapsed] = useState<Record<string, number>>({});
  /** 执行中步骤的本地起始时间：后端只给最终耗时，进行中的数字只能前端计时 */
  const startedAt = useRef(new Map<string, number>());

  // 只有真正在跑的步骤才显示「执行中」：瞬时记录（补全追问、拆解问题等）没有耗时，
  // 不能靠 duration_ms 为空判断，否则回答结束后会一直停在「执行中」。
  const runningIndex = isStreaming ? steps.findIndex((step) => step.running === true) : -1;
  const runningStep = runningIndex >= 0 ? steps[runningIndex] : null;
  const hasRunning = runningIndex >= 0;

  useEffect(() => {
    for (const [index, step] of steps.entries()) {
      const key = `${step.kind}-${index}`;
      if (step.running === true && !startedAt.current.has(key)) {
        startedAt.current.set(key, Date.now());
      }
    }
  }, [steps]);

  useEffect(() => {
    if (!hasRunning) return;
    const timer = window.setInterval(() => {
      const now = Date.now();
      setElapsed((current) => {
        const next = { ...current };
        for (const [key, started] of startedAt.current) next[key] = now - started;
        return next;
      });
    }, 100);
    return () => clearInterval(timer);
  }, [hasRunning, steps]);

  if (steps.length === 0) return null;

  const hasThinking = steps.some((step) => step.kind === "thinking");
  const title = hasThinking ? "已思考" : "已调用工具";
  const duration = steps.reduce((sum, step) => sum + (step.duration_ms ?? 0), 0);
  const meta = [`${steps.length} 步`, formatDuration(duration)].filter(Boolean).join(" · ");

  function toggleStep(index: number): void {
    setOpenSteps((current) => {
      const next = new Set(current);
      if (next.has(index)) next.delete(index);
      else next.add(index);
      return next;
    });
  }

  function elapsedOf(key: string): number {
    return elapsed[key] ?? 0;
  }

  return (
    <section className={styles.root}>
      <button className={styles.head} aria-expanded={isOpen} onClick={() => setIsOpen((open) => !open)}>
        <SparkIcon className={styles.icon} />
        <span className={styles.title}>{isStreaming ? "思考中" : title}</span>
        {isStreaming && (
          <span className={styles.dots} aria-hidden="true">
            <i />
            <i />
            <i />
          </span>
        )}
        <span className={styles.meta} aria-live="polite">
          {isStreaming
            ? runningStep
              ? `${runningStep.title} 已用时${formatDuration(elapsedOf(`${runningStep.kind}-${runningIndex}`))}`
              : `${steps.length} 步`
            : `（${meta}）`}
        </span>
        <ChevronIcon className={cx(styles.chevron, isOpen && styles.chevronOpen)} />
      </button>

      {isOpen && (
        <ol className={styles.list}>
          {steps.map((step, index) => {
            const isStepOpen = openSteps.has(index);
            const key = `${step.kind}-${index}`;
            const isStepRunning = isStreaming && step.running === true;
            return (
              <li key={key} className={styles.step}>
                <button
                  className={styles.stepHead}
                  aria-expanded={isStepOpen}
                  disabled={!step.detail}
                  onClick={() => toggleStep(index)}
                >
                  {step.kind === "tool" ? <ToolIcon className={styles.icon} /> : <SparkIcon className={styles.icon} />}
                  <span className={styles.stepTitle}>{step.title}</span>
                  {!isStepRunning && step.duration_ms !== null && (
                    <span className={styles.stepMeta}>{formatDuration(step.duration_ms)}</span>
                  )}
                  {isStepRunning && (
                    <span className={styles.stepPending}>执行中 · 已用时{formatDuration(elapsedOf(key))}</span>
                  )}
                  {step.detail && <ChevronIcon className={cx(styles.chevron, isStepOpen && styles.chevronOpen)} />}
                </button>
                {isStepOpen && step.detail && <p className={styles.detail}>{step.detail}</p>}
              </li>
            );
          })}
        </ol>
      )}
    </section>
  );
}
