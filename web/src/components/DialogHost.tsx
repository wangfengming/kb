import { useEffect, useId, useRef } from "react";

import { cx } from "@/utils/cx";
import { settleDialog, useDialogRequest } from "@/utils/showDialog";

import styles from "./DialogHost.module.scss";

const FOCUSABLE =
  'button, [href], input, select, textarea, [tabindex]:not([tabindex="-1"])';

export function DialogHost() {
  const request = useDialogRequest();
  const cardRef = useRef<HTMLDivElement>(null);
  const titleId = useId();

  useEffect(() => {
    if (!request) return;
    const previous = document.activeElement as HTMLElement | null;

    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        settleDialog(false);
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
    };

    window.addEventListener("keydown", onKeyDown);
    return () => {
      window.removeEventListener("keydown", onKeyDown);
      previous?.focus?.();
    };
  }, [request]);

  if (!request) return null;

  return (
    <div className={styles.mask} onMouseDown={() => settleDialog(false)}>
      <div
        ref={cardRef}
        className={styles.card}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        onMouseDown={(event) => event.stopPropagation()}
      >
        <h2 id={titleId} className={styles.title}>
          {request.title}
        </h2>
        {request.description && <p className={styles.description}>{request.description}</p>}
        <div className={styles.actions}>
          <button className={styles.cancel} onClick={() => settleDialog(false)}>
            {request.cancelText ?? "取消"}
          </button>
          <button
            autoFocus
            className={cx(styles.confirm, request.danger && styles.danger)}
            onClick={() => settleDialog(true)}
          >
            {request.confirmText ?? "确定"}
          </button>
        </div>
      </div>
    </div>
  );
}

