import { useState } from "react";

import styles from "./MessageEditor.module.scss";

interface Props {
  initial: string;
  onSubmit: (text: string) => void;
  onCancel: () => void;
}

/** 就地编辑提问：占住气泡原来的位置，回车发送、Esc 取消 */
export function MessageEditor({ initial, onSubmit, onCancel }: Props) {
  const [draft, setDraft] = useState(initial);
  const canSend = draft.trim().length > 0;

  function submit(): void {
    if (!canSend) return;
    onSubmit(draft);
  }

  return (
    <div className={styles.root}>
      <textarea
        className={styles.input}
        value={draft}
        rows={1}
        autoFocus
        aria-label="编辑提问"
        onChange={(event) => setDraft(event.target.value)}
        onKeyDown={(event) => {
          // 输入法选词时的回车不算发送
          if (event.nativeEvent.isComposing) return;
          if (event.key === "Enter" && !event.shiftKey) {
            event.preventDefault();
            submit();
          } else if (event.key === "Escape") {
            event.preventDefault();
            onCancel();
          }
        }}
      />
      <div className={styles.actions}>
        <button type="button" className={styles.cancel} onClick={onCancel}>
          取消
        </button>
        <button type="button" className={styles.send} disabled={!canSend} onClick={submit}>
          发送
        </button>
      </div>
    </div>
  );
}
