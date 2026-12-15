# JSONB 字段与接口形状

> 这些结构落在 `messages` / `conversations` 的 JSONB 列里，也直接进入 SSE 与历史接口。
> 约定：字段名 snake_case；id 一律字符串；时间戳用带时区的 ISO 8601；
> 消费方必须忽略未知字段，服务端只做增量演进。

## 1. messages.sources：本轮引用

一轮回答的所有引用，数组顺序就是展示编号。文档命中与网页命中共用同一套编号，
同一 URL / 同一片段重复命中会复用编号。用户消息该列为 `NULL`。

文档命中：

```json
[
  {
    "index": 1,
    "source_type": "document",
    "doc_id": "0b7f3c1e-6a2d-4f0b-9c1e-9d2a1f3c4b5d",
    "doc_name": "Q3财报.pdf",
    "page": 3,
    "heading_path": "二、经营分析 > 华北区",
    "snippet": "华北区三季度收入同比增长 12%……",
    "score": 0.0161
  }
]
```

网页命中：

```json
[
  {
    "index": 2,
    "source_type": "web",
    "title": "示例新闻标题",
    "url": "https://example.com/news/1",
    "snippet": "搜索摘要或网页正文前 300 字……"
  }
]
```

- `index`：从 1 开始，模型用 `[n]` 标注，前端按同一编号渲染引用面板。
- `source_type`：`document` / `web`。前端的去重键：文档看 `(doc_id, snippet 前 120 字)`，网页看 `url`（缺失时退回 `title`）。
- `page` / `heading_path`：可能为 `null`；网页来源没有这两个字段。
- `snippet`：只用于展示。文档切片引用给完整切片正文，前端默认折叠三行、点击展开；
  整篇读取的文档引用与网页引用仍只给前 300 字（整篇正文不进 `sources`，避免消息行体积失控）。
- `score`：**排序分，不是概率**。没走 rerank 时是 RRF 名次分（约 `1/60`），走 rerank 时是 rerank 分；两者量纲不同，不能跨消息比较。
- 网页条目来自搜索供应商，可能带额外字段；前端忽略即可。

## 2. messages.trace：思考与工具轨迹

```json
{
  "steps": [
    {
      "kind": "thinking",
      "title": "理解问题",
      "detail": "判断为知识库问题",
      "duration_ms": 820,
      "running": false
    },
    {
      "kind": "tool",
      "title": "检索知识库",
      "detail": "命中 4 条",
      "duration_ms": 310,
      "running": false
    }
  ],
  "total_ms": 1130
}
```

- `kind`：`thinking` / `tool`。
- `title`：短标签，直接展示；`detail` 可为空。
- `duration_ms`：单步耗时，未知时为空；`total_ms` 是各步之和，不是整轮墙钟。
- `running`：只有当前正在执行的步骤为 `true`，结束后必须置回 `false`。瞬时记录（例如「补全追问」）没有耗时，但也不是执行中；旧消息缺少该字段时按已结束处理。
- 轨迹按发生顺序落库；前端默认折叠，用于解释「为什么走了这条路由 / 为什么这样回答」。

## 3. messages.latency_ms：单轮阶段耗时

```json
{
  "total_ms": 2100,
  "intent_ms": 700,
  "intent_tokens": 120,
  "intent_cache_hit": 1024,
  "retrieval_ms": 350,
  "memory_ms": 40,
  "llm_ms": 900
}
```

- `total_ms`：从本轮开始到落库前的墙钟耗时。
- `intent_ms` / `intent_tokens` / `intent_cache_hit`：意图识别耗时、总 token、输入缓存命中 token；规则短路时这几项为 0。
- `retrieval_ms` / `memory_ms`：预取检索与记忆召回耗时；两者可能并发，因此各项之和不必等于总耗时。
- `llm_ms`：生成阶段耗时。
- 缺失的键按 0 处理；这是排查字段，不是计费依据。

## 4. messages.usage：单轮真实用量

```json
{
  "prompt_tokens": 1234,
  "completion_tokens": 456,
  "total_tokens": 1690,
  "prompt_cache_hit_tokens": 1024,
  "prompt_cache_miss_tokens": 210
}
```

- 一次回答内的意图识别 + agent 各次调用合并后的总量，不是单次模型请求；`conversation_usage` 还会累加首次起名、记忆抽取等后台调用。
- `total_tokens` 统一按 `prompt + completion` 重算，避免供应商重复计入缓存或推理 token。
- `prompt_cache_miss_tokens` 缺失时用 `prompt_tokens - prompt_cache_hit_tokens` 补。
- stub 模型或供应商不返回用量时各计数为 0，键集仍完整；`conversation_usage` 对应累加 0。
- 键名保持供应商口径，列名是记账口径，映射见 [表结构 §5](表结构.md#5-conversation_usage会话累计用量)。

## 5. conversations.memory_ids：本会话接触过的记忆

```json
[
  "3f2c9a10-1b2c-4d5e-8f90-1a2b3c4d5e6f",
  "8a1b2c3d-4e5f-6a7b-8c9d-0e1f2a3b4c5d"
]
```

- 只存 id，排序去重；不存内容、不存快照。
- 每轮从 `memories` 按 id 现读；记忆被删后自然从渲染结果里消失，下次合并时从数组里清掉。
- 没有外键：记忆是用户可随时删除的数据，不应该因为引用关系阻止删除。
- 不要拿它当「本会话用过哪些记忆」的审计日志——只保留当前仍接触的集合。

## 6. SSE `meta` 事件

`meta` 事件不落库，但形状与 `messages` 的元数据对应：

```json
{
  "route": "kb",
  "reason": "问题涉及内部制度",
  "confidence": 0.86,
  "probe_top1": null,
  "sources": [{ "index": 1, "source_type": "document", "doc_id": "…" }]
}
```

- 落库时 `route` / `reason` / `confidence` / `sources` 分别写入同名列。
- `probe_top1` 是预留字段，当前恒为 `null`。

## 7. 演进规则

1. 新增键必须可缺省：旧消息读不到新键时前端仍能渲染。
2. 不改已有键的语义；确需改变时新增键并在前端做版本判断。
3. 删除键前先确认历史消息、导出数据和前端旧版本都不再依赖。
4. JSONB 不建索引；需要过滤或排序的字段必须提升为普通列。
5. 写入方只能有一个领域模块：`messages` 元数据由 `chat/persist.py` 统一组装，避免同一键在不同路径形状不同。

