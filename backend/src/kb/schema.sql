CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_bigm;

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

CREATE INDEX IF NOT EXISTS chunks_bigm ON chunks USING gin (text gin_bigm_ops);
CREATE INDEX IF NOT EXISTS chunks_vec ON chunks USING hnsw (embedding halfvec_cosine_ops);
CREATE INDEX IF NOT EXISTS chunks_doc ON chunks (doc_id, ord);

CREATE TABLE IF NOT EXISTS conversations (
  id uuid PRIMARY KEY,
  title text,
  created_at timestamptz NOT NULL DEFAULT now()
);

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

