# JSONB 字段与接口形状

> 这些结构落在 `messages` / `conversations` 的 JSONB 列里，部分字段也会通过 SSE 或历史接口返回。
> 字段名使用 snake_case。会话、文档和记忆的 UUID 用字符串表示，消息 ID 和切片 ID 用 JSON 数字表示。接口时间戳使用带时区的 ISO 8601，消费方应忽略未知字段。
> 历史消息接口返回 `sources`、`trace` 和 `latency_ms`。`messages.usage` 与 `conversations.memory_ids` 是内部字段。SSE 的 `usage` 事件与会话用量接口返回的是 `context` 和 `cumulative` 快照。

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
    "snippet": "搜索返回的摘要片段……"
  }
]
```

- `index`：从 1 开始，模型用 `[n]` 标注，前端按同一编号渲染引用面板。
- `source_type`：`document` / `web`。Python 在分配引用编号时去重。文档按 `(doc_id, snippet 前 120 字)`，网页按 `url`，缺失时用 `title`。
- `page` / `heading_path`：可能为 `null`；网页来源没有这两个字段。
- `snippet`：供引用面板展示。文档切片引用保留完整切片正文。Python 整篇读文档或直接读网页时保留前 300 字符，联网搜索结果保留供应商返回片段的前 1200 字符。
- `score`：Python 对切片按融合后的 RRF 名次或重排结果赋分。整篇读取的引用固定为 `1.0`，后文补读的切片不带该字段。不同来源的分数不能直接比较。

## 2. messages.trace：思考与工具轨迹

```json
{
  "steps": [
    {
      "kind": "thinking",
      "title": "理解问题",
      "detail": "判断为知识库问题",
      "duration_ms": 820,
      "running": false,
      "name": null
    },
    {
      "kind": "tool",
      "title": "检索知识库",
      "detail": "命中 4 条",
      "duration_ms": 310,
      "running": false,
      "name": "search_knowledge"
    }
  ],
  "total_ms": 1130
}
```

- `kind`：`thinking` / `tool`。
- `title`：短标签，直接展示；`detail` 可为空。
- `duration_ms`：单步耗时，未知时为空；`total_ms` 是各步之和，不是整轮墙钟。
- `name`：可空的工具展示键，例如 `search_knowledge`、`search_history_session` 或 `compact_history`。消费方应兼容缺省值。
- `running`：标记 SSE 中正在执行的步骤。Python 写入历史前统一置为 `false`，旧消息缺少该字段时按已结束处理。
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

- `total_ms`：从本轮开始到落库前的墙钟耗时。续写追加此次耗时，首次生成的各阶段耗时保留原值。
- `intent_ms` / `intent_tokens` / `intent_cache_hit`：意图识别耗时、总 token、输入缓存命中 token；规则短路时这几项为 0。
- `retrieval_ms`：Python 累计 `search_knowledge` 和 `read_document` 工具的执行耗时。
- `memory_ms`：Python 记录取得查询向量后的记忆召回耗时。Spring Cloud 还计入查询向量请求和会话记忆更新，因此两套数据要按相同阶段对比。各阶段字段只记录指定步骤，总耗时还可能包含上下文压缩、读写数据等开销。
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

- 汇总意图识别和本轮 Agent 的模型调用。续写时继续累加到原消息。`conversation_usage` 还会累加首次起名、记忆抽取等后台调用。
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
- 需要注入记忆时读取 `memories` 中的当前内容。已删除的记忆从渲染结果中消失，下一次成功合并时清理无效 ID。
- 没有外键：记忆是用户可随时删除的数据，不应该因为引用关系阻止删除。
- 不要拿它当「本会话用过哪些记忆」的审计日志——只保留当前仍接触的集合。

## 6. SSE `meta` 事件

每轮新回答开始时会推送路由信息，成功生成后还会推送包含最终引用的 `meta`。以下是一次生成结束时的示例。

```json
{
  "route": "kb",
  "reason": "问题涉及内部制度",
  "confidence": 0.86,
  "probe_top1": null,
  "sources": [
    {
      "index": 1,
      "source_type": "document",
      "doc_id": "0b7f3c1e-6a2d-4f0b-9c1e-9d2a1f3c4b5d",
      "doc_name": "休假制度.md",
      "page": null,
      "heading_path": "年假",
      "snippet": "入职满一年后可申请年假。",
      "score": 0.86
    }
  ]
}
```

- 新增助手消息时，`reason` 写入 `route_reason`，`route`、`confidence` 和 `sources` 写入同名列。
- 续写会推送原回答的路由和引用，并把事件的 `reason` 设为「继续上一条回答」。续写落库保留原消息的路由、理由、置信度和引用。
- `probe_top1` 是预留字段，当前恒为 `null`。

## 7. 演进规则

1. 新增键必须可缺省：旧消息读不到新键时前端仍能渲染。
2. 不改已有键的语义；确需改变时新增键并在前端做版本判断。
3. 删除键前先确认历史消息、导出数据和前端旧版本都不再依赖。
4. JSONB 不建索引；需要过滤或排序的字段必须提升为普通列。
5. Python 在 [`chat/service/persist.py`](../../backend/src/kb/chat/service/persist.py) 组装初次回答的元数据，在 [`chat/db/continuation.py`](../../backend/src/kb/chat/db/continuation.py) 按现有结构更新续写结果。

