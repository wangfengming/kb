CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS documents (
  id uuid PRIMARY KEY,
  name text NOT NULL,
  mime text,
  size_bytes bigint NOT NULL DEFAULT 0,
  storage_key text NOT NULL,
  content_hash char(64) NOT NULL UNIQUE,
  status text NOT NULL,
  progress int NOT NULL DEFAULT 0,
  error text,
  page_count int,
  ocr_pages int NOT NULL DEFAULT 0,
  embedding_model text NOT NULL,
  embedding_dim int NOT NULL,
  version int NOT NULL DEFAULT 1,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS chunks (
  id bigserial PRIMARY KEY,
  doc_id uuid NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  ord int NOT NULL,
  page int,
  heading_path text,
  text text NOT NULL,
  parent_text text,
  token_count int,
  ocr boolean NOT NULL DEFAULT false,
  embedding halfvec(1024)
);

-- 关键词检索已改 BM25（chunk_terms），旧的 pg_bigm 索引不再需要，顺手清掉
DROP INDEX IF EXISTS chunks_bigm;
-- 老库升级时自动卸掉扩展，否则换到不带 pg_bigm 的镜像后 dump/恢复会失败
DROP EXTENSION IF EXISTS pg_bigm;
CREATE INDEX IF NOT EXISTS chunks_vec ON chunks USING hnsw (embedding halfvec_cosine_ops);
CREATE INDEX IF NOT EXISTS chunks_doc ON chunks (doc_id, ord);

-- BM25：切片词项、文档频率与全局统计（写入见 common/service/search_index.py）
ALTER TABLE chunks ADD COLUMN IF NOT EXISTS term_count int NOT NULL DEFAULT 0;

CREATE TABLE IF NOT EXISTS chunk_terms (
  chunk_id bigint NOT NULL REFERENCES chunks(id) ON DELETE CASCADE,
  term text NOT NULL,
  tf int NOT NULL,
  PRIMARY KEY (chunk_id, term)
);
CREATE INDEX IF NOT EXISTS chunk_terms_term ON chunk_terms (term);

CREATE TABLE IF NOT EXISTS term_stats (
  term text PRIMARY KEY,
  df int NOT NULL
);

CREATE TABLE IF NOT EXISTS search_stats (
  id smallint PRIMARY KEY DEFAULT 1 CHECK (id = 1),
  chunk_count int NOT NULL DEFAULT 0,
  sum_terms bigint NOT NULL DEFAULT 0,
  avg_terms real NOT NULL DEFAULT 0,
  updated_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE search_stats ADD COLUMN IF NOT EXISTS sum_terms bigint NOT NULL DEFAULT 0;
INSERT INTO search_stats (id) VALUES (1) ON CONFLICT (id) DO NOTHING;

CREATE TABLE IF NOT EXISTS conversations (
  id uuid PRIMARY KEY,
  title text,
  created_at timestamptz NOT NULL DEFAULT now()
);

-- 会话级长期记忆快照与增量：快照固定在前缀里，后续变化追加为 system 消息
ALTER TABLE conversations ADD COLUMN IF NOT EXISTS memory_snapshot jsonb;
ALTER TABLE conversations ADD COLUMN IF NOT EXISTS memory_seen jsonb;
-- 长对话滚动摘要：摘要作为稳定的 system 检查点放在历史之前，只在更新时打断一次前缀
ALTER TABLE conversations ADD COLUMN IF NOT EXISTS summary text;
ALTER TABLE conversations ADD COLUMN IF NOT EXISTS summary_upto bigint;

CREATE TABLE IF NOT EXISTS messages (
  id bigserial PRIMARY KEY,
  conversation_id uuid NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
  role text NOT NULL,
  content text NOT NULL,
  route text,
  confidence real,
  route_reason text,
  probe_top1 real,
  latency_ms jsonb,
  sources jsonb,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS messages_conv ON messages (conversation_id, id);

-- 追问改写后的独立问题；只用于排查检索为什么没命中
ALTER TABLE messages ADD COLUMN IF NOT EXISTS rewritten_query text;
-- 思考/工具轨迹：前端折叠展示，也用于回看为什么走了某条路由
ALTER TABLE messages ADD COLUMN IF NOT EXISTS trace jsonb;

-- 解析产出的原始 markdown：详情页展示用，chunks 只服务检索
ALTER TABLE documents ADD COLUMN IF NOT EXISTS markdown text;

-- 长期记忆：跨会话保留的用户画像 / 偏好 / 关注点
CREATE TABLE IF NOT EXISTS memories (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  kind text NOT NULL,
  content text NOT NULL,
  -- 向量服务不可用时允许为空，召回退回按最近使用排序
  embedding halfvec(1024),
  is_pinned boolean NOT NULL DEFAULT false,
  source_conversation_id uuid REFERENCES conversations(id) ON DELETE SET NULL,
  use_count int NOT NULL DEFAULT 0,
  last_used_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS memories_vec ON memories USING hnsw (embedding halfvec_cosine_ops);
CREATE INDEX IF NOT EXISTS memories_kind ON memories (kind, created_at DESC);

-- 会话累计模型用量：每轮 UPSERT 累加，按会话读取是 O(1)。
-- 与 messages 分表是刻意的：messages 是最大表、翻页与搜索都扫它，
-- 用量是高频改写的计数器，混在一起会加宽宽表并把写放大到会话元数据行。
CREATE TABLE IF NOT EXISTS conversation_usage (
  conversation_id uuid PRIMARY KEY REFERENCES conversations(id) ON DELETE CASCADE,
  input_tokens bigint NOT NULL DEFAULT 0,
  output_tokens bigint NOT NULL DEFAULT 0,
  cache_hit_tokens bigint NOT NULL DEFAULT 0,
  cache_miss_tokens bigint NOT NULL DEFAULT 0,
  updated_at timestamptz NOT NULL DEFAULT now()
);

-- 单轮真实用量（意图识别 + agent 循环内各次调用合并），排查与后续按消息统计用
ALTER TABLE messages ADD COLUMN IF NOT EXISTS usage jsonb;

