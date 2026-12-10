import { useState } from "react";

import cx from "classnames";
import type { ConversationUsage } from "@/api/types";
import { ArrowUpIcon } from "@/icons/ArrowUpIcon";
import { GlobeIcon } from "@/icons/GlobeIcon";
import { StopIcon } from "@/icons/StopIcon";

import type { WebMode } from "../../store";
import styles from "./Composer.module.scss";
import { ContextMeter } from "./ContextMeter";

interface Props {
  isPending: boolean;
  /** 会话历史加载中：此时 conversationId 还没落定，先别发，避免把消息发到新会话 */
  isLoading: boolean;
  isWebSearchAvailable: boolean;
  webMode: WebMode;
  usage: ConversationUsage | null;
  onSend: (text: string) => void;
  onStop: () => void;
  onWebModeChange: (mode: WebMode) => void;
}

export function Composer({
  isPending,
  isLoading,
  isWebSearchAvailable,
  webMode,
  usage,
  onSend,
  onStop,
  onWebModeChange,
}: Props) {
  const [draft, setDraft] = useState("");
  const isSearchOn = webMode !== "off";

  function submit(): void {
    if (!draft.trim() || isPending || isLoading) return;
    onSend(draft);
    setDraft("");
  }

  return (
    <footer className={styles.root}>
      <div className={styles.box}>
        <textarea
          className={styles.input}
          value={draft}
          placeholder={isLoading ? "正在加载会话…" : "向知识库提问"}
          disabled={isLoading}
          rows={1}
          aria-label="提问内容"
          onChange={(event) => setDraft(event.target.value)}
          onKeyDown={(event) => {
            // 输入法选词时的回车不算发送
            if (event.nativeEvent.isComposing) return;
            if (event.key === "Enter" && !event.shiftKey) {
              event.preventDefault();
              submit();
            }
          }}
        />
        <div className={styles.tools}>
          {isWebSearchAvailable && (
            <button
              type="button"
              className={cx(styles.pill, isSearchOn && styles.pillActive)}
              aria-pressed={isSearchOn}
              title="知识库没答案时，用公网搜索结果补充"
              onClick={() => onWebModeChange(isSearchOn ? "off" : "auto")}
            >
              <GlobeIcon />
              联网
            </button>
          )}
          <ContextMeter usage={usage} />
          <button
            type="button"
            className={cx(styles.submit, isPending && styles.stop)}
            aria-label={isPending ? "停止生成" : "发送"}
            onClick={isPending ? onStop : submit}
            disabled={!isPending && (!draft.trim() || isLoading)}
          >
            {isPending ? <StopIcon /> : <ArrowUpIcon />}
          </button>
        </div>
      </div>
      <p className={styles.disclaimer}>内容由 AI 生成，请以引用原文为准</p>
    </footer>
  );
}
