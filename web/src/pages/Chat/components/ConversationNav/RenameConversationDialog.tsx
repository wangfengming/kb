import { useEffect, useId, useRef, useState, type FormEvent } from "react";

import styles from "./RenameConversationDialog.module.scss";

interface Props {
  initialTitle: string;
  onClose: () => void;
  /** 返回 false 表示保存失败，弹窗留在原地让用户重试 */
  onSubmit: (title: string) => Promise<boolean>;
}

const FOCUSABLE = 'button, input, [tabindex]:not([tabindex="-1"])';

/** 重命名会话：回车提交、Esc 取消；失败留在弹窗里给重试机会 */
export function RenameConversationDialog({ initialTitle, onClose, onSubmit }: Props) {
  const [title, setTitle] = useState(initialTitle);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [hasError, setHasError] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);
  const cardRef = useRef<HTMLFormElement>(null);
  const titleId = useId();
  const descriptionId = useId();

  useEffect(() => {
    const previous = document.activeElement as HTMLElement | null;
    inputRef.current?.select();

    function onKeyDown(event: KeyboardEvent): void {
      if (event.key === "Escape") {
        event.preventDefault();
        onClose();
        return;
      }
      if (event.key !== "Tab" || !cardRef.current) return;
      const nodes = [...cardRef.current.querySelectorAll<HTMLElement>(FOCUSABLE)];
      if (!nodes.length) return;
      const first = nodes[0];
      const last = nodes[nodes.length - 1];
      const isLeavingBackwards = event.shiftKey && document.activeElement === first;
      const isLeavingForwards = !event.shiftKey && document.activeElement === last;
      if (!isLeavingBackwards && !isLeavingForwards) return;
      event.preventDefault();
      (isLeavingBackwards ? last : first).focus();
    }

    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("keydown", onKeyDown);
      previous?.focus?.();
    };
  }, [onClose]);

  async function submit(event: FormEvent<HTMLFormElement>): Promise<void> {
    event.preventDefault();
    const trimmed = title.trim();
    if (!trimmed || isSubmitting) return;
    setIsSubmitting(true);
    setHasError(false);
    const isSaved = await onSubmit(trimmed);
    setIsSubmitting(false);
    if (isSaved) onClose();
    else setHasError(true);
  }

  return (
    <div className={styles.mask} onMouseDown={onClose}>
      <form
        ref={cardRef}
        className={styles.card}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        aria-describedby={descriptionId}
        onSubmit={(event) => void submit(event)}
        onMouseDown={(event) => event.stopPropagation()}
      >
        <h2 id={titleId} className={styles.title}>
          重命名会话
        </h2>
        <p id={descriptionId} className={styles.description}>
          保持简短且易于识别
        </p>
        <input
          ref={inputRef}
          className={styles.input}
          value={title}
          maxLength={80}
          autoFocus
          aria-label="会话标题"
          onChange={(event) => setTitle(event.target.value)}
        />
        {hasError && (
          <p className={styles.error} role="alert">
            重命名失败，请重试
          </p>
        )}
        <div className={styles.actions}>
          <button type="button" className={styles.cancel} onClick={onClose}>
            取消
          </button>
          <button type="submit" className={styles.confirm} disabled={!title.trim() || isSubmitting}>
            {isSubmitting ? "保存中…" : "确定"}
          </button>
        </div>
      </form>
    </div>
  );
}
