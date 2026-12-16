export interface Doc {
  id: string;
  name: string;
  mime: string | null;
  size_bytes: number;
  status: "pending" | "parsing" | "chunking" | "embedding" | "ready" | "failed";
  progress: number;
  error: string | null;
  page_count: number | null;
  ocr_pages: number;
  embedding_model: string;
  embedding_dim: number;
  created_at: string;
  updated_at: string;
}

export interface Chunk {
  ord: number;
  page: number | null;
  heading_path: string | null;
  text: string;
  ocr: boolean;
}

export interface DocumentContent {
  /** 解析产出的原始 markdown；旧版本解析的文档为 null */
  markdown: string | null;
  page_count: number | null;
  status: string;
}

export interface SearchHit {
  chunk_id: number;
  doc_id: string;
  doc_name: string;
  page: number | null;
  heading_path: string | null;
  text: string;
  score: number;
  similarity: number;
}

export interface SearchResponse {
  query: string;
  /** ES 查询分词器的切词结果，前端据此高亮；ES 不可用时是原词切分 */
  terms: string[];
  summary: string;
  /** true 时排序依据是 rerank 分，score 才是可展示的相关度 */
  reranked: boolean;
  hits: SearchHit[];
}

export interface Health {
  ok: boolean;
  embedding_provider: string;
  rerank_provider: string;
  llm_provider: string;
  web_search_enabled: boolean;
}

export interface MessageRow {
  id: number;
  role: "user" | "assistant";
  content: string;
  route: "kb" | "web" | "chat" | null;
  sources: Source[] | null;
  trace: TracePayload | null;
  created_at: string;
  /** 用户点「停止」后保留的半截回答 */
  stopped: boolean;
}

export interface ChatStep {
  kind: "thinking" | "tool";
  title: string;
  detail: string | null;
  duration_ms: number | null;
  /** 仅当前正在执行的步骤为 true；旧消息没有这个字段，按已完成处理 */
  running?: boolean;
  /** 工具步骤的展示键：一般是工具名，按参数细分时带后缀；旧消息缺字段时图标退回通用样式 */
  name?: string | null;
}

export interface TracePayload {
  steps: ChatStep[];
  total_ms: number;
}

export interface MessagePage {
  messages: MessageRow[];
  has_more: boolean;
}

/** 会话搜索范围：仅标题，或标题 + 消息正文（不是「只搜正文」） */
export type SearchScope = "title" | "title_and_content";

export interface ConversationRow {
  id: string;
  title: string;
  message_count: number;
  last_active_at: string;
  /** 内容命中时的片段；只搜索标题时不返回 */
  snippet?: string;
}

export interface Source {
  index: number;
  source_type: "document" | "web";
  doc_id?: string;
  doc_name?: string;
  page?: number | null;
  heading_path?: string | null;
  snippet?: string;
  score?: number;
  title?: string;
  url?: string;
}

export type MemoryKind = "profile" | "preference" | "context";

export type MemoryOrigin = "manual" | "extracted";

export interface MemoryRow {
  id: string;
  kind: MemoryKind;
  content: string;
  origin: MemoryOrigin;
  is_pinned: boolean;
  use_count: number;
  source_conversation_id: string | null;
  last_used_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface ChatMeta {
  route: "kb" | "web" | "chat";
  reason: string;
  confidence: number;
  probe_top1: number | null;
  sources: Source[];
}

export interface ContextUsage {
  used_tokens: number;
  compaction_at_tokens: number;
  hard_ceiling_tokens: number;
  remaining_tokens: number;
  /** 相对自动压缩水位，可能大于 1 */
  ratio: number;
}

export interface CumulativeUsage {
  input_tokens: number;
  output_tokens: number;
  cache_hit_tokens: number;
  cache_miss_tokens: number;
  /** 命中 token / 输入 token */
  cache_hit_ratio: number;
}

export interface ConversationUsage {
  context: ContextUsage;
  cumulative: CumulativeUsage;
}

export type StreamEvent =
  | { type: "session"; conversation_id: string }
  /** 起名回来后的标题：服务端已落库，前端只更新侧栏与页头 */
  | { type: "title"; conversation_id: string; title: string }
  /** 用户消息落库后回传的真实 id；前端用它替换乐观插入的本地 id */
  | { type: "user"; message_id: number }
  | { type: "trace"; trace: TracePayload }
  | { type: "retract" }
  | { type: "meta"; meta: ChatMeta }
  | { type: "token"; text: string }
  | { type: "usage"; usage: ConversationUsage }
  /** 续写时带 message_id 与拼接后的全文，前端直接替换那条消息 */
  | { type: "done"; content: string; message_id?: number }
  | { type: "error"; message: string };
