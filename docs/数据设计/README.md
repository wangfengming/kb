# 数据设计

> 状态：2026-12-11 按当前代码整理。
> DDL 的唯一来源是 `backend/src/kb/schema.sql`，ORM 映射在各领域 `models.py`，
> 搜索索引定义见[检索索引](检索索引.md)。
> 本文解释「为什么这样存」；与代码冲突时以代码为准，并回来改本文。
> `docs/架构/架构选型.md` §8 保留数据模型形状摘要，逐字段说明、索引清单与取舍见本文；
> 两者不一致时以 `schema.sql` 为准。

## 文档索引

| 文档 | 内容 |
|---|---|
| [表结构](表结构.md) | 6 张 PG 表的字段、索引、状态机、约束与取舍 |
| [JSON 字段](JSON字段.md) | `sources` / `trace` / `usage` / `latency_ms` / `memory_ids` 的契约与样例 |
| [检索索引](检索索引.md) | 切片、会话标题和会话消息的 ES 索引，涵盖写入、对账与重建 |
| [本地文件与任务队列](本地文件与任务队列.md) | `var/` 目录、内容寻址、Redis 键与失败恢复 |

## 1. 存储分工

| 存储 | 存什么 | 是否权威 | 丢失后的后果 |
|---|---|---|---|
| Postgres + pgvector | 文档、切片、会话、消息、记忆、会话累计用量 | 唯一真源 | 业务数据无法恢复 |
| Elasticsearch `kb_chunks` | 切片的 `doc_id` / `version` / 正文倒排 | 派生 | 关键词检索不可用；启动对账时按 PG 重建 |
| Elasticsearch `kb_conversations` | 会话标题与首条提问 | 派生 | 侧栏搜索降级为 PG `LIKE`；启动对账时重建 |
| Elasticsearch `kb_messages` | 消息正文的倒排索引 | 派生 | 历史会话检索不可用；侧栏含内容搜索降级为 PG `LIKE` |
| 本地 `var/files` | 上传的原始文件（内容寻址） | 原始副本，不可从 PG 反推 | 已解析正文与向量仍在，但无法重新解析；只能重新上传 |
| 本地 `var/tmp` | 上传中的临时文件 | 临时 | 无影响 |
| Redis | ARQ 任务队列与任务结果 | 运行态 | 未执行任务丢失，需调 `POST /api/documents/{id}/reprocess` |
| Langfuse | 模型 / 工具 / 检索 trace | 可选派生 | 观测缺失，业务不受影响 |

两条总原则：

1. **PG 先提交，派生存储后写**。写 ES 失败可以重建，写 PG 失败没有补偿来源。
2. **派生存储可以随时清空重放**。新增检索字段时，先保证 PG 有对应列，再考虑是否进 ES。

## 2. 关系

```mermaid
erDiagram
    documents ||--o{ chunks : "doc_id / 级联删除"
    conversations ||--o{ messages : "conversation_id / 级联删除"
    conversations ||--o| conversation_usage : "conversation_id / 级联删除"
```

- `memories.source_conversation_id` 指向 `conversations`，删除会话时置空（`SET NULL`），记忆本身保留。
- `conversations.memory_ids` 是 JSONB 数组，只做逻辑引用，没有外键；记忆删除后由下次合并自愈清理。
- `chunks` 只属于一篇文档，重新解析会整篇替换；不存在跨文档共享的切片。

## 3. 数据流

**文档入库**

```
上传 → var/tmp 临时文件 → SHA-256 去重 → var/files/<hash><后缀>
     → documents(pending) → Redis 入队
     → parsing(10) → chunking(40) → embedding(55)
     → 单事务：替换 chunks + 写 markdown + documents(ready, 100)
     → ES 批量写切片 → 删除同文档低版本条目
```

**对话一轮**

```
确认会话 → 按需压缩历史，保存摘要和消息边界 → 加载历史 → 识别意图和召回记忆
        → 写入本轮用户消息 → 生成回答，按需调用检索或其他工具
        → 同事务写入助手消息并累加会话用量
```

编辑重发在压缩阶段之后、加载历史之前替换旧问答。重新生成沿用已保存的提问。
首问起名和符合条件的记忆抽取在后台执行，各自累加用量。完整分支见[主 Agent Loop](../../README.md#主-agent-loop)。

**记忆**

```
人工新增 / 对话抽取 → 可选 embedding → memories
召回：profile 常驻 + 置顶优先 + 问题向量余弦距离 top K
     → use_count + 1、last_used_at = now()
超过 MEMORY_MAX_ITEMS 时淘汰最久未用的非置顶条目
```

## 4. 必须保持的不变量

1. `documents.content_hash` 唯一：同一份文件只对应一篇文档，重复上传返回已有记录。
2. 切片的写入与删除只在 `documents.version` 匹配时发生；过期任务不能改当前文档。
3. 同一文档的 `chunks` 整篇替换，不做逐条增量更新；引用编号 `chunk.id` 在替换后失效。
4. 本轮对话用量与助手消息的累加在同一事务；消息写失败时用量不能先记。后台起名/记忆抽取的用量在任务完成后单独累加，会话已删除时跳过。
5. `conversations.memory_ids` 只存 id，不存内容；每轮从 `memories` 现读当前值。
6. ES 的目标状态是只含 `status='ready'` 文档的切片；回表时再次按 `status` 过滤，残留条目不会进入答案。
7. 向量统一为 `halfvec(1024)`；换 embedding 模型或维度必须全量重算，不能只改配置。
8. JSONB 字段只增不改：新增键要有默认值语义，删除键前先确认历史消息仍能渲染。

## 5. 变更规则

- `schema.sql` 只描述当前最终结构，不保留 `ALTER` / `DROP` 历史；上线后的结构变更走版本化迁移。
- 加列优先可空或带默认值；需要回填时先上线代码兼容两种形状，再补数据。
- 需要过滤、排序、唯一性或外键的字段不要塞进 JSONB；JSONB 只放展示型、整块读写的结构。
- 改 ES mapping 后必须重建索引：`kb_chunks` 当前没有自动 mapping 对比，改字段要先删索引再让启动流程重建；
  `kb_conversations` 会在启动时检测 mapping 不一致并自动重建。
- 改 `embedding_dim` 需要同时改 `halfvec(...)` 列、重算全部切片与记忆向量，否则新旧向量不可比较。

## 6. 数据保留与清理

| 数据 | 保留策略 | 删除后果 |
|---|---|---|
| `documents` / `chunks` / `var/files` | 手动删除，无回收站 | `chunks` 级联、文件删除、ES 按 `doc_id` 清理 |
| `conversations` / `messages` / `conversation_usage` | 手动删除，无 TTL | 消息与用量级联；清理 ES 的会话标题和消息条目 |
| 消息正文 | 永久保留 | 滚动摘要只压缩上下文，**不删除**历史消息 |
| `memories` | 非置顶最多 200 条，置顶不限 | 超出后淘汰最久未用；删除会话不删除记忆 |
| `var/tmp` | 上传结束即清理 | 进程崩溃可能留下临时文件，确认没有上传任务后可手动清空 |
| ES 索引 | 无独立保留策略 | 随时可从 PG 重建 |

没有软删除、版本历史或审计日志；需要「误删恢复」只能依赖 PG / 文件备份。

