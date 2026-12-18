# 数据设计

> Python 和 Spring Cloud 共用 [6 张业务表的定义](../../backend/src/kb/schema.sql)。Spring Cloud 还初始化 [入库任务表](../../backend-java/service/src/main/resources/java-schema.sql)。
> 两套后端默认使用独立的数据库、索引名和文件目录，见[并行启动和接口对比](../并行后端/同时启动和接口对比.md)。
> 下文的流程以 Python 为例，Spring Cloud 的文件、队列和索引差异见对应章节。

## 文档索引

| 文档 | 内容 |
|---|---|
| [表结构](表结构.md) | 6 张共用业务表和 Spring Cloud 入库任务表的字段、索引与约束 |
| [JSON 字段](JSON字段.md) | `sources` / `trace` / `usage` / `latency_ms` / `memory_ids` 的契约与样例 |
| [检索索引](检索索引.md) | 切片、会话标题和会话消息的 ES 索引，涵盖写入、对账与重建 |
| [本地文件与任务队列](本地文件与任务队列.md) | 两套后端的文件命名、任务持久化与失败恢复 |

## 1. 存储分工

| 存储 | 存什么 | 是否权威 | 丢失后的后果 |
|---|---|---|---|
| Postgres + pgvector | 文档、切片、会话、消息、记忆和会话累计用量。Spring Cloud 同时存入库任务 | 业务记录与 Spring Cloud 任务的权威来源 | 业务数据和 Spring Cloud 任务需从 PG 备份恢复 |
| Elasticsearch 切片索引 | 切片的 `doc_id` / `version` / 正文倒排 | 派生 | 关键词召回暂时不可用，向量召回仍可用 |
| Elasticsearch 会话标题索引 | 会话标题与首条提问 | 派生 | 索引查询失败时，侧栏搜索降级为 PG 包含匹配 |
| Elasticsearch 会话消息索引 | 消息正文的倒排索引 | 派生 | 历史会话检索暂时不可用。侧栏含内容搜索在索引查询失败时降级为 PG 包含匹配 |
| 本地 `var/files` | 上传的原始文件 | 原始副本 | 已解析正文与向量仍在。预览、下载或重新解析需要按 `storage_key` 恢复原件 |
| 本地 `var/tmp` | 上传中的临时文件 | 临时 | 无影响 |
| Redis | Python 存 ARQ 任务与结果。Spring Cloud 用于健康检查 | Python 任务的运行态 | Python 未执行的任务丢失，可调 `POST /api/documents/{id}/reprocess` 补投 |
| Langfuse | 模型 / 工具 / 检索 trace | 可选派生 | 观测缺失，业务不受影响 |

两条总原则：

1. **PG 先提交，ES 后写**。索引写失败时可从 PG 重放。
2. **索引字段可从 PG 重建**。字段可以来自业务列，也可以从业务记录计算，例如会话索引中的首条提问。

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
停止时有已输出正文才会保存半截回答。续写沿用该消息的 ID，在同一事务中追加正文、更新消息元数据并累加会话用量。
续写沿用原有引用，完成后清除 `stopped`。续写期间再次停止且已经输出新正文时，保存增量并保留 `stopped`。
首问起名和符合条件的记忆抽取在后台执行，各自累加用量。完整分支见[主 Agent Loop](../../README.md#主-agent-loop)和[停止生成与续写](../../README.md#停止生成与续写)。

**记忆**

```
人工新增 / 修改正文 → 向量化成功 → memories
对话抽取 → 向量化，失败时可存空向量 → memories
召回：按画像、问题向量和最近使用情况取候选 → 按 id 去重并计使用次数
新增或抽取写入后按 MEMORY_MAX_ITEMS 清理超额的非置顶条目
```

## 4. 必须保持的不变量

1. `documents.content_hash` 唯一：同一份文件只对应一篇文档，重复上传返回已有记录。
2. 入库替换 PG 切片前校验任务读取的 `documents.version`。Spring Cloud 还校验任务租约。删除文档时由外键级联清除切片。
3. 同一文档的 `chunks` 整篇替换，重跑会分配新的 `chunks.id`。已有回答的引用保存在 `messages.sources`，切片替换后仍可展示已保存的摘录。
4. 本轮对话用量与助手消息的累加在同一事务；消息写失败时用量不能先记。后台起名/记忆抽取的用量在任务完成后单独累加，会话已删除时跳过。
5. `conversations.memory_ids` 保存记忆 ID。需要注入记忆时，从 `memories` 读取当前内容。
6. ES 的目标状态是只含 `status='ready'` 文档的切片；回表时再次按 `status` 过滤，残留条目不会进入答案。
7. 向量统一为 `halfvec(1024)`；换 embedding 模型或维度必须全量重算，不能只改配置。
8. JSONB 字段只增不改：新增键要有默认值语义，删除键前先确认历史消息仍能渲染。

## 5. 变更规则

- `schema.sql` 只描述当前最终结构，不保留 `ALTER` / `DROP` 历史；上线后的结构变更走版本化迁移。
- 加列优先可空或带默认值；需要回填时先上线代码兼容两种形状，再补数据。
- 需要过滤、排序、唯一性或外键的字段不要塞进 JSONB；JSONB 只放展示型、整块读写的结构。
- 改 ES mapping 时按[索引对账与重建规则](检索索引.md#4-对账与重建)处理。Python 的两个会话索引会在启动时对比 mapping，切片索引需显式重建才能应用字段变更。
- 改 `embedding_dim` 需要同时改 `halfvec(...)` 列、重算全部切片与记忆向量，否则新旧向量不可比较。

## 6. 数据保留与清理

| 数据 | 保留策略 | 删除后果 |
|---|---|---|
| `documents` / `chunks` / `var/files` | 手动删除，无回收站 | `chunks` 级联、文件删除、ES 按 `doc_id` 清理 |
| `conversations` / `messages` / `conversation_usage` | 手动删除，无 TTL | 消息与用量级联；清理 ES 的会话标题和消息条目 |
| 消息正文 | 无 TTL。编辑、重新生成或删除会话会清除相应消息 | 滚动摘要只改变模型看到的上下文，历史原文仍可查阅 |
| `memories` | 新增或抽取写入后，非置顶条目按 `MEMORY_MAX_ITEMS`（默认 200）裁剪 | 清理最久未使用的非置顶条目。删除会话时保留记忆 |
| `var/tmp` | 上传结束即清理 | 进程崩溃可能留下临时文件，确认没有上传任务后可手动清空 |
| ES 索引 | 无独立保留策略 | 随时可从 PG 重建 |

没有软删除、版本历史或审计日志；需要「误删恢复」只能依赖 PG / 文件备份。

