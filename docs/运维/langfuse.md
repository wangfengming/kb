# Langfuse 观测

> 定位：**线上排障与质量回溯**，不是本地调试玩具。产品内 `messages.trace` 继续保留（前端折叠展示）；
> Langfuse 提供跨请求的 span 树、完整 prompt、工具输入输出与按会话回放。

## 1. 能看到什么

一轮问答（根 span `chat.turn`）下会挂这些子 span：

| span | 来源 | 关键内容 |
|---|---|---|
| `intent.classify` | `chat/intent.py` | 分类输入输出、token、缓存命中 |
| `retrieval.search` | `retrieval/retrieval.py` | 问题、命中的引用编号与分数 |
| `es.search` | `retrieval/es_index.py` | BM25 召回条数 |
| `embedding` | `providers.embed` | query / document 类型与批大小（不采集正文） |
| `rerank` | `providers.rerank` | 候选数、耗时 |
| `search_knowledge` / `web_search` / `read_url` | LangChain 工具 | 工具入参、返回值（截断后） |
| 模型 generation | LangChain callback | 完整 messages、回答、推理内容、token 与缓存 |
| `memory.recall` / `memory.remember` | `memory/service.py` | 召回条数、抽取结果 |
| `url.fetch` / `web.search` | `chat/urltool.py`、`providers.web_search` | 抓取与搜索的耗时、结果数 |

会话用 `session_id=conversation_id` 关联，同一会话的多轮可以在 Sessions 里连续回放。

## 2. 本地 / 内网自托管

```bash
cp docker/langfuse/.env.example docker/langfuse/.env   # 改掉所有密钥
docker compose -f docker/langfuse/compose.yaml --env-file docker/langfuse/.env up -d --wait
```

只把 Web 绑在 `127.0.0.1:3000`，MinIO 的 S3 端口（媒体链接）与控制台绑在 `127.0.0.1:9090/9091`；
Postgres、ClickHouse、Redis 不发布端口，避免和 `compose.yaml` 里的同名服务抢端口。

首次启动用 `LANGFUSE_INIT_*` 自动建组织、项目和 API 密钥，把同一组密钥写进 `backend/.env`：

```dotenv
LANGFUSE_HOST=http://127.0.0.1:3000
LANGFUSE_PUBLIC_KEY=pk-lf-local
LANGFUSE_SECRET_KEY=sk-lf-local
LANGFUSE_ENVIRONMENT=local
LANGFUSE_RELEASE=<可选：提交号>
```

## 3. 生产部署要点

- **网络**：Langfuse 只在内网；对外通过反向代理 + 认证暴露，或干脆不暴露。不要直接把 3000 端口开到公网。
- **密钥**：`NEXTAUTH_SECRET`、`SALT`、`ENCRYPTION_KEY`、`CLICKHOUSE_PASSWORD`、`REDIS_AUTH`、
  `MINIO_ROOT_PASSWORD` 全部按团队密钥管理发放，不写进镜像或仓库。
- **容量**：Observability 数据在 ClickHouse，原始事件在 MinIO；按日增量做磁盘告警，
  并在 Langfuse 项目设置里配置 retention（按需保留 7/30 天）。
- **采样**：流量大时用 `LANGFUSE_SAMPLE_RATE` 降采样；排障期间可临时调回 1.0。
- **内容体积与隐私**：`LANGFUSE_MAX_CHARS` 对每个字段截断（默认 2000 字），避免整篇文档进观测库；
  导出前统一走 `mask`，不会把未截断的正文写入 ClickHouse。
- **环境标识**：生产设 `LANGFUSE_ENVIRONMENT=production`，`LANGFUSE_RELEASE` 填版本号或提交号，
  便于把质量变化归因到具体发布。
- **升级**：web 与 worker 用同一个 `LANGFUSE_VERSION`，先读 release notes 再升；
  按官方升级说明执行数据库迁移，升级前备份 Postgres / ClickHouse / MinIO 数据。

## 4. 降级与关闭

- 两个 KEY 任一为空：`kb/observability.py` 全部走空操作，没有客户端、没有上报、没有额外线程。
- 需要临时停掉上报但保留配置：设 `LANGFUSE_TRACING_ENABLED=false`，无需删 KEY。
- 服务不可达：上报走 SDK 的批处理队列，失败只记日志；问答链路不受影响。
- 退出时 `main` / `worker` 各自 `flush + shutdown`，进程退出不丢最后一批 span。

## 5. 排障入口

| 现象 | 先看 |
|---|---|
| 这一轮答错/答非所问 | Traces → 按 `session_id` 过滤 → 看 generation 的 messages 与工具输出 |
| 检索没命中 | 看 `retrieval.search` 的命中条数与 `es.search` / `embedding` 子 span 的失败原因 |
| 回答很慢 | 看根 span 下各子 span 的耗时占比；和 `messages.latency_ms` 对照 |
| 成本异常 | 按 `route` tag 过滤，看 generation 的 token 与缓存命中 |
| 某类问题集中出错 | 用 tag（`chat` / `kb` / `web`）与 environment 组合筛选 |

## 6. 与评测的分工

Langfuse 回答「这一次为什么错」；`backend/evals/` 回答「这套参数是不是更好」。
两者都要，但改动检索/分块/提示词时必须先跑评测，再进 Langfuse 看个案。
