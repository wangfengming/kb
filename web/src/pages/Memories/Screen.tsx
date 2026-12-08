import { useEffect, useState } from "react";
import type { FormEvent } from "react";

import type { MemoryKind } from "@/api/types";

import { MemoryItem } from "./components/MemoryItem";
import { addMemory, refreshMemories, useMemories } from "./store";
import { groupMemories, isMemoryKind, KIND_LABELS, KIND_ORDER } from "./utils";
import styles from "./Screen.module.scss";

const PLACEHOLDER: Record<MemoryKind, string> = {
  preference: "例如：回答先给结论，再列依据",
  profile: "例如：我是负责报销系统的前端开发",
  context: "例如：最近在整理 2026 年差旅制度",
};

export function MemoriesScreen() {
  const { items, isLoading, error } = useMemories();
  const [kind, setKind] = useState<MemoryKind>("preference");
  const [draft, setDraft] = useState("");
  const [query, setQuery] = useState("");
  const [isAdding, setIsAdding] = useState(false);

  useEffect(() => {
    void refreshMemories();
  }, []);

  const keyword = query.trim();
  const visible = keyword ? items.filter((item) => item.content.includes(keyword)) : items;
  const groups = groupMemories(visible);

  async function submit(event: FormEvent<HTMLFormElement>): Promise<void> {
    event.preventDefault();
    const text = draft.trim();
    if (!text || isAdding) return;
    setIsAdding(true);
    const ok = await addMemory(text, kind);
    setIsAdding(false);
    if (ok) setDraft("");
  }

  return (
    <section className={styles.root}>
      <header className={styles.head}>
        <h1 className={styles.title}>记忆</h1>
        <span className={styles.count}>{items.length} 条</span>
        <input
          className={styles.search}
          value={query}
          placeholder="筛选记忆"
          aria-label="筛选记忆"
          onChange={(event) => setQuery(event.target.value)}
        />
      </header>

      <p className={styles.hint}>
        跨会话保留的身份、偏好与关注点。每轮按相关度注入，置顶的每轮必带；文档知识不写进这里。
      </p>

      <form className={styles.composer} onSubmit={(event) => void submit(event)}>
        <select
          className={styles.kind}
          value={kind}
          aria-label="记忆类型"
          onChange={(event) => {
            const next = event.target.value;
            if (isMemoryKind(next)) setKind(next);
          }}
        >
          {KIND_ORDER.map((item) => (
            <option key={item} value={item}>
              {KIND_LABELS[item]}
            </option>
          ))}
        </select>
        <input
          className={styles.input}
          value={draft}
          maxLength={120}
          placeholder={PLACEHOLDER[kind]}
          aria-label="记忆内容"
          onChange={(event) => setDraft(event.target.value)}
        />
        <button className={styles.submit} disabled={!draft.trim() || isAdding}>
          {isAdding ? "保存中…" : "添加"}
        </button>
      </form>

      {error && (
        <p className={styles.error} role="alert">
          {error}
        </p>
      )}

      {isLoading && <p className={styles.empty}>加载中…</p>}
      {!isLoading && groups.length === 0 && (
        <p className={styles.empty}>
          {items.length ? "没有匹配的记忆" : "还没有记忆。在问答里说「记住…」，或在这里手动添加。"}
        </p>
      )}
      {groups.length > 0 && (
        <div className={styles.ledger}>
          {groups.map((group) => (
            <section key={group.kind} className={styles.group}>
              <h2 className={styles.groupLabel}>
                {KIND_LABELS[group.kind]}
                <span>{group.items.length}</span>
              </h2>
              <ul className={styles.list}>
                {group.items.map((memory) => (
                  <MemoryItem key={memory.id} memory={memory} />
                ))}
              </ul>
            </section>
          ))}
        </div>
      )}
    </section>
  );
}
