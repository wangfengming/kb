-- 数据库最终状态：只建当前结构，不保留历史迁移语句。
-- 上线后结构变更走版本化迁移，不要往这里补 ALTER / DROP。

CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS documents (
  id uuid PRIMARY KEY,
  name text NOT NULL,
  mime text,
  size_bytes bigint NOT NULL DEFAULT 0,
  storage_key text NOT NULL,
  content_hash varchar(64) NOT NULL UNIQUE,
  status text NOT NULL,
  progress int NOT NULL DEFAULT 0,
  error text,
  page_count int,
  ocr_pages int NOT NULL DEFAULT 0,
  embedding_model text NOT NULL,
  embedding_dim int NOT NULL,
  version int NOT NULL DEFAULT 1,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  -- 解析产出的原始 markdown：详情页展示用，chunks 只服务检索
  markdown text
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

CREATE INDEX IF NOT EXISTS chunks_vec ON chunks USING hnsw (embedding halfvec_cosine_ops);
CREATE INDEX IF NOT EXISTS chunks_doc ON chunks (doc_id, ord);

CREATE TABLE IF NOT EXISTS conversations (
  id uuid PRIMARY KEY,
  -- 建会话时留空，首轮起名回来再填；侧栏在此之前显示占位词
  title text,
  created_at timestamptz NOT NULL DEFAULT now(),
  -- 本会话接触过的记忆 id：只存选择，不存值。值每轮从 memories 现读，
  -- 模型看到的永远是当前真值，不存在"快照旧值 + 补丁纠正"这种要模型自己仲裁的状态
  memory_ids jsonb,
  -- 长对话滚动摘要：摘要作为稳定的 system 检查点放在历史之前，只在更新时打断一次前缀
  summary text,
  summary_upto bigint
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
  created_at timestamptz NOT NULL DEFAULT now(),
  -- 追问改写后的独立问题；只用于排查检索为什么没命中
  rewritten_query text,
  -- 思考/工具轨迹：前端折叠展示，也用于回看为什么走了某条路由
  trace jsonb,
  -- 单轮真实用量（意图识别 + agent 循环内各次调用合并），排查与后续按消息统计用
  usage jsonb,
  -- 用户点「停止」时保留的半截回答：前端标「已停止」，重新生成会整条替换
  stopped boolean NOT NULL DEFAULT false
);
CREATE INDEX IF NOT EXISTS messages_conv ON messages (conversation_id, id);

-- 长期记忆：跨会话保留的用户画像 / 偏好 / 关注点
CREATE TABLE IF NOT EXISTS memories (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  kind text NOT NULL,
  content text NOT NULL,
  -- 最近一次写入正文的来源：manual 人工添加/编辑，extracted 对话抽取覆盖。
  -- 与 source_conversation_id 分开（那是最初来源会话，会话删除会置空，不要用它倒推来源）
  origin text NOT NULL DEFAULT 'manual'
    CHECK (origin IN ('manual', 'extracted')),
  -- 向量服务不可用时允许为空，召回退回按最近使用排序
  embedding halfvec(1024),
  is_pinned boolean NOT NULL DEFAULT false,
  -- 最初的来源会话，可能已被删除（ON DELETE SET NULL）；最近写入来源看 origin
  source_conversation_id uuid REFERENCES conversations(id) ON DELETE SET NULL,
  use_count int NOT NULL DEFAULT 0,
  last_used_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS memories_vec ON memories USING hnsw (embedding halfvec_cosine_ops);
CREATE INDEX IF NOT EXISTS memories_kind ON memories (kind, created_at DESC);
-- 会话删除时 ON DELETE SET NULL 需要按来源会话定位行；当前表小，仍按生产口径显式建索引
CREATE INDEX IF NOT EXISTS memories_source_conv ON memories (source_conversation_id);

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

