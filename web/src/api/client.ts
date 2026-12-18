import type {
  Chunk,
  ConversationRow,
  ConversationUsage,
  Doc,
  DocumentContent,
  Health,
  MemoryKind,
  MemoryRow,
  MessagePage,
  SearchScope,
  SearchResponse,
  StreamEvent,
} from "./types";

export async function getHealth(): Promise<Health> {
  const res = await fetch("/api/health");
  if (!res.ok) throw new Error("服务状态不可用");
  return (await res.json()) as Health;
}

export async function listMessages(
  convId: string,
  before?: number,
  limit = 50,
  signal?: AbortSignal,
): Promise<MessagePage> {
  const params = new URLSearchParams({ limit: String(limit) });
  if (before !== undefined) params.set("before", String(before));
  const res = await fetch(`/api/conversations/${convId}/messages?${params}`, { signal });
  if (!res.ok) throw new Error("会话加载失败");
  return (await res.json()) as MessagePage;
}

export async function getConversationUsage(convId: string): Promise<ConversationUsage> {
  const res = await fetch(`/api/conversations/${convId}/usage`);
  if (!res.ok) throw new Error("会话用量加载失败");
  return (await res.json()) as ConversationUsage;
}

export async function listConversations(query = "", scope: SearchScope = "title"): Promise<ConversationRow[]> {
  const params = new URLSearchParams();
  if (query.trim()) params.set("q", query.trim());
  // 只把默认值省掉：新增范围时这里不必再改，也不会静默退化成只搜标题
  if (query.trim() && scope !== "title") params.set("scope", scope);
  const suffix = params.size ? `?${params}` : "";
  const res = await fetch(`/api/conversations${suffix}`);
  if (!res.ok) throw new Error("会话列表加载失败");
  return (await res.json()) as ConversationRow[];
}

export async function deleteConversation(id: string): Promise<void> {
  const res = await fetch(`/api/conversations/${id}`, { method: "DELETE" });
  if (!res.ok && res.status !== 404) throw new Error("删除会话失败");
}

export async function renameConversation(id: string, title: string): Promise<void> {
  const res = await fetch(`/api/conversations/${id}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ title }),
  });
  if (!res.ok) throw new Error("重命名失败");
}

/** 只接受最新一次响应，避免轮询与手动刷新互相覆盖 */
let docsSeq = 0;

export async function listDocuments(): Promise<Doc[]> {
  const mine = ++docsSeq;
  const res = await fetch("/api/documents");
  if (!res.ok) throw new Error("文档列表加载失败");
  const docs = (await res.json()) as Doc[];
  if (mine !== docsSeq) throw new Error("stale");
  return docs;
}

export async function deleteDocument(id: string): Promise<void> {
  const res = await fetch(`/api/documents/${id}`, { method: "DELETE" });
  if (!res.ok && res.status !== 404) throw new Error("删除失败");
}

export async function getDocument(id: string): Promise<Doc> {
  const res = await fetch(`/api/documents/${id}`);
  if (res.status === 404) throw new Error("文档不存在");
  if (!res.ok) throw new Error("文档加载失败");
  return (await res.json()) as Doc;
}

/** 原文件地址：浏览器按 MIME 内联预览（PDF/图片）或下载 */
export function documentFileUrl(id: string): string {
  return `/api/documents/${id}/file`;
}

export async function listChunks(id: string, limit = 50, offset = 0): Promise<Chunk[]> {
  const params = new URLSearchParams({ limit: String(limit), offset: String(offset) });
  const res = await fetch(`/api/documents/${id}/chunks?${params}`);
  if (!res.ok) throw new Error("切片加载失败");
  return (await res.json()) as Chunk[];
}

export async function getDocumentContent(id: string): Promise<DocumentContent> {
  const res = await fetch(`/api/documents/${id}/content`);
  if (res.status === 404) throw new Error("文档不存在");
  if (!res.ok) throw new Error("正文加载失败");
  return (await res.json()) as DocumentContent;
}

export async function reprocessDocument(id: string): Promise<void> {
  const res = await fetch(`/api/documents/${id}/reprocess`, { method: "POST" });
  if (!res.ok) {
    const payload = (await res.json().catch(() => ({}))) as { detail?: string };
    throw new Error(payload.detail ?? "重新处理失败");
  }
}

export async function searchChunks(query: string, limit = 10): Promise<SearchResponse> {
  const params = new URLSearchParams({ q: query, limit: String(limit) });
  const res = await fetch(`/api/search?${params}`);
  if (!res.ok) {
    const payload = (await res.json().catch(() => ({}))) as { detail?: string };
    throw new Error(payload.detail ?? "检索失败");
  }
  return (await res.json()) as SearchResponse;
}

export async function listMemories(): Promise<MemoryRow[]> {
  const res = await fetch("/api/memories");
  if (!res.ok) throw new Error("记忆加载失败");
  return (await res.json()) as MemoryRow[];
}

export async function createMemory(body: { content: string; kind: MemoryKind }): Promise<MemoryRow> {
  const res = await fetch("/api/memories", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error(await _detail(res, "保存记忆失败"));
  return (await res.json()) as MemoryRow;
}

export async function updateMemory(
  id: string,
  body: { content?: string; kind?: MemoryKind; is_pinned?: boolean },
): Promise<MemoryRow> {
  const res = await fetch(`/api/memories/${id}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error(await _detail(res, "修改记忆失败"));
  return (await res.json()) as MemoryRow;
}

export async function deleteMemory(id: string): Promise<void> {
  const res = await fetch(`/api/memories/${id}`, { method: "DELETE" });
  if (!res.ok && res.status !== 404) throw new Error("删除记忆失败");
}

async function _detail(res: Response, fallback: string): Promise<string> {
  const payload = (await res.json().catch(() => ({}))) as { detail?: string };
  return payload.detail ?? fallback;
}

/** fetch 没有上传进度，必须用 XHR */
export function uploadDocument(file: File, onProgress: (percent: number) => void): Promise<Doc> {
  const xhr = new XMLHttpRequest();
  const form = new FormData();
  form.append("file", file);

  return new Promise<Doc>((resolve, reject) => {
    xhr.open("POST", "/api/documents");
    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable) {
        onProgress(Math.round((event.loaded / event.total) * 100));
      }
    };
    xhr.onload = () => {
      if (xhr.status !== 202 && xhr.status !== 200) {
        onProgress(-1);
        reject(new Error(_errorText(xhr)));
        return;
      }
      onProgress(100);
      const payload = JSON.parse(xhr.responseText) as { document: Doc };
      resolve(payload.document);
    };
    xhr.onerror = () => {
      onProgress(-1);
      reject(new Error("网络错误"));
    };
    xhr.send(form);
  });
}

function _errorText(xhr: XMLHttpRequest): string {
  try {
    const payload = JSON.parse(xhr.responseText) as { detail?: string };
    return payload.detail ?? `上传失败 ${xhr.status}`;
  } catch {
    return `上传失败 ${xhr.status}`;
  }
}

/** POST + SSE：EventSource 不支持 POST 与自定义 header，只能手写解析 */
export async function streamChat(
  body: {
    message: string;
    conversation_id: string | null;
    doc_ids: string[] | null;
    web_mode: "off" | "auto" | "force";
    regenerate?: boolean;
    /** 编辑重发：要改写的最后一条提问 */
    edit_message_id?: number;
    /** 续写：被停止的助手消息 id；此时 message 为空 */
    continue_message_id?: number;
  },
  onEvent: (event: StreamEvent) => void,
  signal: AbortSignal,
): Promise<void> {
  const res = await fetch("/api/chat", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    signal,
  });
  if (!res.ok || !res.body) {
    const detail = await res.text();
    throw new Error(detail || `请求失败 ${res.status}`);
  }

  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += value;
    let boundary = buffer.indexOf("\n\n");
    while (boundary >= 0) {
      _dispatch(buffer.slice(0, boundary), onEvent);
      buffer = buffer.slice(boundary + 2);
      boundary = buffer.indexOf("\n\n");
    }
  }
}

function _dispatch(frame: string, onEvent: (event: StreamEvent) => void): void {
  let event = "message";
  const dataLines: string[] = [];
  for (const line of frame.split("\n")) {
    if (line.startsWith("event:")) event = line.slice(6).trim();
    else if (line.startsWith("data:")) dataLines.push(line.slice(5).trim());
  }
  if (!dataLines.length) return;
  const data = JSON.parse(dataLines.join("\n"));

  if (event === "session") {
    onEvent({ type: "session", conversation_id: data.conversation_id });
  } else if (event === "title" && typeof data.title === "string") {
    onEvent({ type: "title", conversation_id: data.conversation_id, title: data.title });
  } else if (event === "user") {
    onEvent({ type: "user", message_id: data.message_id });
  } else if (event === "meta") {
    onEvent({ type: "meta", meta: data });
  } else if (event === "trace") {
    onEvent({ type: "trace", trace: data });
  } else if (event === "retract") {
    onEvent({ type: "retract" });
  } else if (event === "token") {
    onEvent({ type: "token", text: data.text });
  } else if (event === "usage") {
    onEvent({ type: "usage", usage: data as ConversationUsage });
  } else if (event === "done") {
    onEvent({
      type: "done",
      content: data.content,
      message_id: typeof data.message_id === "number" ? data.message_id : undefined,
    });
  } else if (event === "error") {
    onEvent({ type: "error", message: data.message });
  }
}
