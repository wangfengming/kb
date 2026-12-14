# Langfuse 观测

> 定位：**线上排障与质量回溯**，不是本地调试玩具。产品内 `messages.trace` 继续保留（前端折叠展示）；
> Langfuse 提供跨请求的 span 树、完整 prompt、工具输入输出与按会话回放。

## 1. 能看到什么

一轮问答（根 span `chat.turn`）下会挂这些子 span：

| span | 来源 | 关键内容 |
|---|---|---|
| `intent.classify` | `chat/generation/intent.py` | 问题、摘要与历史长度，分类结果、token、缓存命中 |
| `retrieval.search` | `retrieval/retrieval.py` | 检索问题、文档范围、命中条数与分数 |
| `es.search` | `retrieval/es_index.py` | BM25 召回条数 |
| `embedding` | `providers/embedding.py` | query / document 类型与批大小（不采集正文） |
| `rerank` | `providers/rerank.py` | 候选数、耗时 |
| `search_knowledge` / `web_search` / `read_url` | LangChain 工具 | 工具入参、返回值（截断后） |
| 模型 generation | LangChain callback | 完整 messages、回答、推理内容、token 与缓存 |
| `memory.recall` / `memory.remember` | `memory/service.py` | 召回条数、抽取结果 |
| `url.fetch` / `web.search` | `chat/generation/urltool.py`、`providers/web.py` | 抓取与搜索的耗时、结果数 |

会话用 `session_id=conversation_id` 关联，同一会话的多轮可以在 Sessions 里连续回放。

## 2. 本地 / 内网自托管

```bash
cp docker/langfuse/.env.example docker/langfuse/.env
# 三个密钥必须自己生成，留空时 compose 会直接报错退出
sed -i '' "s/^NEXTAUTH_SECRET=.*/NEXTAUTH_SECRET=$(openssl rand -hex 32)/" docker/langfuse/.env
sed -i '' "s/^SALT=.*/SALT=$(openssl rand -hex 32)/" docker/langfuse/.env
sed -i '' "s/^ENCRYPTION_KEY=.*/ENCRYPTION_KEY=$(openssl rand -hex 32)/" docker/langfuse/.env
docker compose -f docker/langfuse/compose.yaml --env-file docker/langfuse/.env up -d --wait
```

只把 Web 绑在 `127.0.0.1:3000`，MinIO 的 S3 端口（媒体链接）与控制台绑在 `127.0.0.1:9090/9091`；
Postgres、ClickHouse、Redis 不发布端口，避免和 `compose.yaml` 里的同名服务抢端口。

> Docker 直连 Hub 受限时（常见于国内网络）：给 Docker Desktop 配 HTTP 代理，或先从可用镜像源拉取，
> 再 `docker tag` 成 compose 里的同名镜像。不要直接改 compose 的镜像地址，升级时容易和官方版本漂移。

### 2.1 首次登录

`LANGFUSE_INIT_*` 只在**第一次启动、数据库为空**时生效，自动建组织 / 项目 / 用户并签发密钥。
用 `.env` 里的邮箱和密码登录 <http://127.0.0.1:3000>：

```text
LANGFUSE_INIT_USER_EMAIL=kb@example.com
LANGFUSE_INIT_USER_PASSWORD=change-me-please
```

改这两个值不会重建已有项目；要重来只能清空 Langfuse 数据卷（`down -v`，会删掉全部观测数据）。

### 2.2 接入应用

把同一组项目密钥写进 `backend/.env`，然后重启 API 与 worker：

```dotenv
LANGFUSE_HOST=http://127.0.0.1:3000
LANGFUSE_PUBLIC_KEY=pk-lf-local
LANGFUSE_SECRET_KEY=sk-lf-local
LANGFUSE_SERVICE_NAME=kb              # OTel service.name
LANGFUSE_ENVIRONMENT=local
LANGFUSE_RELEASE=<可选：提交号>
```

不配 KEY 也能跑，只是不产生任何上报。

### 2.3 确认接上了

先做一次鉴权检查（需要服务已启动）：

```bash
cd backend && uv run python - <<'PY'
from kb import observability
client = observability.client()
print("enabled:", observability.enabled())
if client is None:
    print("auth: 未配置 KEY")
else:
    try:
        print("auth:", client.auth_check())
    except Exception as exc:
        print("auth failed:", exc)
PY
```

应输出 `enabled: True` 与 `auth: True`。然后问一次问题，几秒内打开 Langfuse → Tracing → Traces，
按 `session.id` 过滤，能看到 `chat.turn` 根 span 与子 span 即接入完成。

## 3. 生产部署要点

- **网络**：Langfuse 只在内网；对外通过反向代理 + 认证暴露，或干脆不暴露。不要直接把 3000 端口开到公网。
- **密钥**：`NEXTAUTH_SECRET`、`SALT`、`ENCRYPTION_KEY`、`CLICKHOUSE_PASSWORD`、`REDIS_AUTH`、
  `MINIO_ROOT_PASSWORD` 全部按团队密钥管理发放，不写进镜像或仓库。
- **容量**：Observability 数据在 ClickHouse，原始事件在 MinIO；按日增量做磁盘告警，
  并在 Langfuse 项目设置里配置 retention（按需保留 7/30 天）。
- **采样**：流量大时用 `LANGFUSE_SAMPLE_RATE` 降采样；排障期间可临时调回 1.0。
- **内容体积与隐私**：`LANGFUSE_MAX_CHARS` 对每个字段截断（默认 2000 字），避免整篇文档进观测库；
  导出前统一走 `mask`，不会把未截断的正文写入 ClickHouse。
- **trace 名称**：取问题前 80 字（换行折叠为空格），会出现在 Traces 列表；按项目访问权限管理。
- **环境标识**：生产设 `LANGFUSE_ENVIRONMENT=production`，`LANGFUSE_RELEASE` 填版本号或提交号，
  便于把质量变化归因到具体发布。
- **升级**：web 与 worker 用同一个 `LANGFUSE_VERSION`，先读 release notes 再升；
  按官方升级说明执行数据库迁移，升级前备份 Postgres / ClickHouse / MinIO 数据。

## 4. 降级与关闭

- 两个 KEY 任一为空：`kb/common/observability.py` 全部走空操作，没有客户端、没有上报、没有额外线程。
- 测试环境（`pytest`）默认不导出：避免夹具与安全用例污染观测库；需要验证导出时手工关掉该保护。
- 需要临时停掉上报但保留配置：设 `LANGFUSE_TRACING_ENABLED=false`，无需删 KEY。
- 服务不可达：上报走 SDK 的批处理队列，失败只记日志；问答链路不受影响。
- 退出时 `main` / `worker` 各自 `flush + shutdown`，进程退出不丢最后一批 span。

## 5. 排障入口

| 现象 | 先看 |
|---|---|
| 这一轮答错/答非所问 | Traces → 按 `session_id` 过滤 → 看 generation 的 messages 与工具输出 |
| 检索没命中 | 看 `retrieval.search` 的命中条数与 `es.search` / `embedding` 子 span 的失败原因 |
| 回答很慢 | 看根 span 下各子 span 的耗时占比；和 `messages.latency_ms` 对照 |
| 成本异常 | 按根 span 的 `metadata.route` 过滤，看 generation 的 token 与缓存命中 |
| 某类问题集中出错 | 用 `metadata.route`（`chat` / `kb` / `web`）、`chat` tag 与 environment 组合筛选 |

### 没有数据时先查什么

1. `backend/.env` 里两个 KEY 是否都非空，API 是否重启过；
2. `LANGFUSE_TRACING_ENABLED` 是否为 `true`，`LANGFUSE_SAMPLE_RATE` 是否被调成 0；
3. `uv run python -m ...` 的鉴权检查是否 `auth: True`（False 通常是 host / 密钥 / 项目不匹配）；
4. 应用日志里是否有 `Failed to export spans`（服务不可达或超时）；
5. SDK 是批量上报，停止请求后等 1–2 秒再刷新页面。

## 6. 与评测的分工

Langfuse 回答「这一次为什么错」；`backend/evals/` 回答「这套参数是不是更好」。
两者都要，但改动检索/分块/提示词时必须先跑评测，再进 Langfuse 看个案。
