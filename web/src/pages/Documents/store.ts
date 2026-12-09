import { useSyncExternalStore } from "react";

import {
  deleteDocument,
  listDocuments,
  reprocessDocument,
  uploadDocument,
} from "@/api/client";
import type { Doc } from "@/api/types";
import { createEmitter } from "@/utils/emitter";

const POLL_MS = 2000;
const TERMINAL = new Set(["ready", "failed"]);
const UPLOAD_CONCURRENCY = 3;
const NOTICE_MS = 4000;

interface DocumentsState {
  items: Record<string, Doc>;
  order: string[];
  uploading: Record<string, number>;
  selected: string[];
  error: string | null;
  notice: string | null;
}

let state: DocumentsState = {
  items: {},
  order: [],
  uploading: {},
  selected: [],
  error: null,
  notice: null,
};
let timer: ReturnType<typeof setInterval> | null = null;
let noticeTimer: number | null = null;
let running = 0;
const pendingFiles: File[] = [];
const changes = createEmitter();

const read = () => state;

function commit(next: DocumentsState): void {
  state = next;
  changes.emit();
  schedule();
}

function hasInFlight(): boolean {
  return state.order.some((id) => !TERMINAL.has(state.items[id].status));
}

function schedule(): void {
  const shouldPoll = changes.size > 0 && hasInFlight();
  if (shouldPoll && timer === null) {
    timer = setInterval(poll, POLL_MS);
  } else if (!shouldPoll && timer !== null) {
    clearInterval(timer);
    timer = null;
  }
}

async function poll(): Promise<void> {
  try {
    const docs = await listDocuments();
    commit({
      ...state,
      items: Object.fromEntries(docs.map((doc) => [doc.id, doc])),
      order: docs.map((doc) => doc.id),
      selected: state.selected.filter((id) => docs.some((doc) => doc.id === id)),
    });
  } catch {
    // 失败不特殊处理：下一 tick 自然重试
  }
}

function subscribe(onChange: () => void): () => void {
  const unsubscribe = changes.subscribe(onChange);
  schedule();
  return () => {
    unsubscribe();
    schedule();
  };
}

export function useDocuments(): DocumentsState {
  return useSyncExternalStore(subscribe, read);
}

export function refreshDocuments(): void {
  void poll();
}

export function setNotice(notice: string | null): void {
  if (noticeTimer !== null) {
    clearTimeout(noticeTimer);
    noticeTimer = null;
  }
  commit({ ...state, notice });
  if (notice !== null) {
    noticeTimer = window.setTimeout(() => {
      noticeTimer = null;
      commit({ ...state, notice: null });
    }, NOTICE_MS);
  }
}

// ---------------------------------------------------------------- 选择

export function toggleSelect(id: string): void {
  const isSelected = state.selected.includes(id);
  commit({
    ...state,
    selected: isSelected
      ? state.selected.filter((selectedId) => selectedId !== id)
      : [...state.selected, id],
  });
}

export function toggleSelectAll(): void {
  const allSelected = state.order.every((id) => state.selected.includes(id));
  commit({ ...state, selected: allSelected ? [] : [...state.order] });
}

export function clearSelection(): void {
  commit({ ...state, selected: [] });
}

// ---------------------------------------------------------------- 操作

export async function reprocessDocuments(ids: string[]): Promise<void> {
  if (!ids.length) return;
  try {
    await Promise.all(ids.map(reprocessDocument));
    commit({ ...state, selected: [], error: null });
    setNotice(`已重新入队 ${ids.length} 个文档`);
  } catch (error) {
    commit({ ...state, error: error instanceof Error ? error.message : "重新处理失败" });
  }
  refreshDocuments();
}

export function removeDocument(id: string): void {
  removeLocal(id);
  void deleteDocument(id)
    .then(() => setNotice("已删除"))
    .catch(() => {
      commit({ ...state, error: "删除失败" });
      refreshDocuments();
    });
}

// ---------------------------------------------------------------- 上传

export function uploadFiles(files: File[]): void {
  pendingFiles.push(...files);
  pump();
}

function pump(): void {
  while (running < UPLOAD_CONCURRENCY && pendingFiles.length) {
    const file = pendingFiles.shift()!;
    running += 1;
    void uploadOne(file).finally(() => {
      running -= 1;
      pump();
    });
  }
}

async function uploadOne(file: File): Promise<void> {
  const tempId = `upload-${crypto.randomUUID()}`;
  commit({
    ...state,
    items: { ...state.items, [tempId]: optimisticDoc(tempId, file) },
    order: [tempId, ...state.order],
    uploading: { ...state.uploading, [tempId]: 0 },
  });

  try {
    const doc = await uploadDocument(file, (percent) => {
      if (percent >= 0) setUploading(tempId, percent);
    });
    removeLocal(tempId);
    commit({
      ...state,
      items: { ...state.items, [doc.id]: doc },
      order: [doc.id, ...state.order],
      error: null,
    });
  } catch (error) {
    removeLocal(tempId);
    commit({ ...state, error: error instanceof Error ? error.message : "上传失败" });
  } finally {
    clearUploading(tempId);
    refreshDocuments();
  }
}

function optimisticDoc(id: string, file: File): Doc {
  return {
    id,
    name: file.name,
    mime: file.type,
    size_bytes: file.size,
    status: "pending",
    progress: 0,
    error: null,
    page_count: null,
    ocr_pages: 0,
    embedding_model: "",
    embedding_dim: 0,
    created_at: new Date().toISOString(),
    updated_at: new Date().toISOString(),
  };
}

function setUploading(id: string, percent: number): void {
  commit({ ...state, uploading: { ...state.uploading, [id]: percent } });
}

function clearUploading(id: string): void {
  const uploading = { ...state.uploading };
  delete uploading[id];
  commit({ ...state, uploading });
}

function removeLocal(id: string): void {
  const items = { ...state.items };
  delete items[id];
  commit({
    ...state,
    items,
    order: state.order.filter((docId) => docId !== id),
    selected: state.selected.filter((docId) => docId !== id),
  });
}

