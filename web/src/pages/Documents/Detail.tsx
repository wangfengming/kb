import { useEffect, useMemo, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";

import { getDocument, getDocumentContent, listChunks } from "@/api/client";
import type { Chunk, Doc, DocumentContent } from "@/api/types";
import { Markdown } from "@/components/Markdown";
import { cx } from "@/utils/cx";
import { formatSize } from "@/utils/format";
import { showDialog } from "@/utils/showDialog";

import { DocumentBody } from "./components/DocumentBody";
import { DocumentMeta } from "./components/DocumentMeta";
import { removeDocument, reprocessDocuments } from "./store";
import { groupChunks, statusText, statusTone } from "./utils";
import styles from "./Detail.module.scss";

const PAGE_SIZE = 50;
const TERMINAL = new Set(["ready", "failed"]);

export function DocumentDetailScreen() {
  const { docId = "" } = useParams();
  const navigate = useNavigate();
  const [doc, setDoc] = useState<Doc | null>(null);
  const [content, setContent] = useState<DocumentContent | null>(null);
  const [chunks, setChunks] = useState<Chunk[]>([]);
  const [hasMore, setHasMore] = useState(false);
  const [isLoadingMore, setIsLoadingMore] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const sections = useMemo(() => groupChunks(chunks), [chunks]);

  useEffect(() => {
    let cancelled = false;
    void getDocument(docId)
      .then((next) => {
        if (!cancelled) setDoc(next);
      })
      .catch((err: Error) => {
        if (!cancelled) setError(err.message);
      });
    return () => {
      cancelled = true;
    };
  }, [docId]);

  // 解析中每 2s 刷新一次，状态落定自动停
  useEffect(() => {
    if (!doc || TERMINAL.has(doc.status)) return;
    const timer = window.setTimeout(() => {
      void getDocument(doc.id).then(setDoc).catch(() => undefined);
    }, 2000);
    return () => clearTimeout(timer);
  }, [doc]);

  // 正文优先用解析产出的 markdown；旧文档没有则退回切片拼接
  useEffect(() => {
    if (doc?.status !== "ready") return;
    let cancelled = false;
    void getDocumentContent(docId)
      .then((next) => {
        if (!cancelled) setContent(next);
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [docId, doc?.status]);

  useEffect(() => {
    if (doc?.status !== "ready" || content?.markdown) return;
    let cancelled = false;
    void listChunks(docId, PAGE_SIZE, 0)
      .then((rows) => {
        if (cancelled) return;
        setChunks(rows);
        setHasMore(rows.length === PAGE_SIZE);
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [docId, doc?.status, content?.markdown]);

  async function loadMore(): Promise<void> {
    setIsLoadingMore(true);
    try {
      const rows = await listChunks(docId, PAGE_SIZE, chunks.length);
      setChunks((previous) => [...previous, ...rows]);
      setHasMore(rows.length === PAGE_SIZE);
    } finally {
      setIsLoadingMore(false);
    }
  }

  async function confirmReprocess(): Promise<void> {
    const confirmed = await showDialog({
      title: "重新处理文档",
      description: "会重新解析并覆盖现有切片，原向量不再保留。",
      confirmText: "开始处理",
    });
    if (!confirmed) return;
    await reprocessDocuments([docId]);
    setDoc(await getDocument(docId));
  }

  async function confirmDelete(): Promise<void> {
    const confirmed = await showDialog({
      title: "删除文档",
      description: `「${doc?.name ?? ""}」的切片与原始文件会一起删除，无法恢复。`,
      confirmText: "删除",
      danger: true,
    });
    if (!confirmed) return;
    removeDocument(docId);
    navigate("/documents");
  }

  return (
    <section className={styles.root}>
      <div className={styles.toolbar}>
        <button className={styles.back} onClick={() => navigate("/documents")}>
          <span aria-hidden="true">←</span> 返回文档
        </button>
        <div className={styles.actions}>
          <button className={styles.button} onClick={() => void confirmReprocess()}>
            重新处理
          </button>
          <button className={cx(styles.button, styles.danger)} onClick={() => void confirmDelete()}>
            删除
          </button>
        </div>
      </div>

      {error && (
        <p className={styles.error} role="alert">
          {error}
        </p>
      )}

      <article className={styles.paper}>
        <header className={styles.paperHead}>
          <h1 className={styles.title}>{doc?.name ?? "文档详情"}</h1>
          {doc && <DocMetaLine doc={doc} />}
        </header>

        {doc && (
          <details className={styles.info}>
            <summary className={styles.infoTrigger}>文档信息</summary>
            <DocumentMeta doc={doc} />
          </details>
        )}

        {!doc && <p className={styles.loading}>加载中…</p>}

        {doc?.status === "ready" && content?.markdown && (
          <Markdown text={content.markdown} variant="reading" />
        )}

        {doc?.status === "ready" && content && !content.markdown && (
          <p className={styles.hint}>
            这篇文档由旧版本解析，没有保存段落结构。点「重新处理」可恢复原始换行与格式。
          </p>
        )}

        {doc?.status === "ready" && (!content || !content.markdown) && (
          <DocumentBody
            sections={sections}
            hasMore={hasMore}
            isLoadingMore={isLoadingMore}
            onLoadMore={() => void loadMore()}
          />
        )}

        {doc && doc.status !== "ready" && (
          <p className={styles.loading}>{statusText(doc)}…</p>
        )}
      </article>
    </section>
  );
}

/** 一行元信息：状态、页数、大小、向量模型 */
function DocMetaLine({ doc }: { doc: Doc }) {
  return (
    <p className={styles.meta}>
      <span className={styles[statusTone(doc)]}>
        <i className={styles.dot} />
        {statusText(doc)}
      </span>
      <span>
        {doc.page_count ? `${doc.page_count} 页` : "—"}
        {doc.ocr_pages > 0 ? `（${doc.ocr_pages} 页 OCR）` : ""}
      </span>
      <span>{formatSize(doc.size_bytes)}</span>
      {doc.embedding_model && <span>{doc.embedding_model}</span>}
    </p>
  );
}

