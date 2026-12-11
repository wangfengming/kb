import { memo, useState } from "react";
import { Link } from "react-router-dom";

import cx from "classnames";
import type { MemoryRow } from "@/api/types";
import { showDialog } from "@/components/Dialog";

import { removeMemory, saveMemory, setPinned } from "../../store";
import { formatMoment, KIND_LABELS, ORIGIN_LABELS } from "../../utils";
import styles from "./MemoryItem.module.scss";

interface Props {
  memory: MemoryRow;
}

export const MemoryItem = memo(function MemoryItem({ memory }: Props) {
  const [isEditing, setIsEditing] = useState(false);
  const [isSaving, setIsSaving] = useState(false);
  const [draft, setDraft] = useState(memory.content);

  function startEditing(): void {
    setDraft(memory.content);
    setIsEditing(true);
  }

  async function save(): Promise<void> {
    const text = draft.trim();
    if (!text || text === memory.content) {
      setIsEditing(false);
      return;
    }
    setIsSaving(true);
    const ok = await saveMemory(memory.id, text);
    setIsSaving(false);
    if (ok) setIsEditing(false);
  }

  async function confirmDelete(): Promise<void> {
    const confirmed = await showDialog({
      title: "删除这条记忆",
      description: "删除后不会再注入任何回答，且无法恢复。",
      confirmText: "删除",
      danger: true,
    });
    if (confirmed) await removeMemory(memory.id);
  }

  if (isEditing) {
    return (
      <li className={styles.root}>
        <textarea
          className={styles.editor}
          value={draft}
          maxLength={120}
          rows={2}
          autoFocus
          aria-label="编辑记忆内容"
          placeholder="输入记忆内容"
          onChange={(event) => setDraft(event.target.value)}
        />
        <div className={styles.editorActions}>
          <button className={styles.action} onClick={() => setIsEditing(false)}>
            取消
          </button>
          <button className={styles.primary} disabled={!draft.trim() || isSaving} onClick={() => void save()}>
            {isSaving ? "保存中…" : "保存"}
          </button>
        </div>
      </li>
    );
  }

  return (
    <li className={cx(styles.root, memory.is_pinned && styles.pinned)}>
      <div className={styles.body}>
        <p className={styles.content}>{memory.content}</p>
        <p className={styles.meta}>
          <span>{KIND_LABELS[memory.kind]}</span>
          <span>{ORIGIN_LABELS[memory.origin]}</span>
          <span>使用 {memory.use_count} 次</span>
          {memory.last_used_at && <span>最近 {formatMoment(memory.last_used_at)}</span>}
          {memory.source_conversation_id && (
            <Link className={styles.source} to={`/chat/${memory.source_conversation_id}`}>
              来源会话
            </Link>
          )}
        </p>
      </div>
      <div className={styles.actions}>
        <button
          className={cx(styles.action, memory.is_pinned && styles.active)}
          aria-pressed={memory.is_pinned}
          onClick={() => void setPinned(memory.id, !memory.is_pinned)}
        >
          {memory.is_pinned ? "已置顶" : "置顶"}
        </button>
        <button className={styles.action} onClick={startEditing}>
          编辑
        </button>
        <button className={cx(styles.action, styles.danger)} onClick={() => void confirmDelete()}>
          删除
        </button>
      </div>
    </li>
  );
});
