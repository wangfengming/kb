# 知识库问答（本地开发版）

上传 PDF / Word / PPT / Excel / Markdown / TXT / CSV / HTML，异步解析入库，关键词 + 向量混合检索，Agent 对话并给出原文引用；
跨会话保留用户偏好与背景（自动抽取 + 人工维护）。

问答基于已上传文档的检索片段与引用；需要让系统回答文件内容时，先把文件上传到知识库。

架构取舍见 [docs/架构/架构选型.md](docs/架构/架构选型.md)，检索与成本优化记录见
[docs/架构/问答检索与成本优化.md](docs/架构/问答检索与成本优化.md)，编码与评审规则见
[docs/规范/编码规范.md](docs/规范/编码规范.md)。**当前只面向本地调试，不做部署。**

## 目录

按领域分目录，每个领域内部再分 api / db / service / utils；跨领域能力放 `common`。

```
backend/
  src/kb/
    main.py             应用装配、异常映射
    worker.py           arq worker 入口
    schema.sql
    common/
      api.py            健康检查
      config.py
      db.py             连接池与建表
      es.py             ES 客户端与通用请求（建索引、批量写、按查询删）
      errors.py
      service/          外部协议适配（providers）、混合检索（retrieval）
      utils/            解析、分块、存储
    documents/
      api.py            上传 / 列表 / 删除 / 重试 / 切片
      db.py             documents + chunks
      service.py        上传登记与异步入库
      utils.py
    chat/
      api.py            SSE 对话、历史消息
      db.py             messages 与用量记账
      conversations_db.py
                        会话行、记忆与摘要状态
      conversations.py
                        会话列表与标题检索（ES）、改名、删除
      conversation_index.py
                        会话标题的 ES 索引、写路径与启动对账
      service.py        路由、生成编排
      utils.py          提示词与引用拼装
    memory/
      api.py            记忆的列表 / 新增 / 修改 / 删除
      db.py             memories + 向量召回
      service.py        召回注入、轮次抽取、上限淘汰
      guard.py          写入守卫：区分用户事实与对助手的指令
      utils.py          抽取提示词与解析
  tests/
web/
  src/
    api/                client 与类型（types.ts）
    components/         公共组件
    utils/              公共工具
    pages/
      Chat/{Screen.tsx, components/, utils/, store.ts, stream.ts}
      Documents/{Screen.tsx, components/, utils/, store.ts}
      Search/{Screen.tsx, components/, utils/, store.ts}
      Memories/{Screen.tsx, components/, utils/, store.ts}
docs/                   架构与规范
scripts/                本地环境脚本
```

## 一、环境

三个依赖都用 Docker：Postgres 16（pgvector）、Redis、Elasticsearch（IK 分词，关键词检索）。
另有可选的 Kibana（ES 可视化，业务不依赖）。

```bash
./scripts/setup-local.sh
```

没有 Docker Desktop 时用 Colima：`brew install colima docker docker-compose && colima start`。
应用（API / worker / web）仍在本机跑，保留热重载。

### Elasticsearch（关键词检索必需）

关键词路走 ES + IK：`text` 建索引时用 `ik_max_word`、查询时用 `ik_smart`；向量仍在 pgvector，
两路在应用层做 RRF 后再 rerank。

```bash
docker compose up -d --build elasticsearch
curl -s 'http://127.0.0.1:9200/_cat/plugins?v'   # 应看到 analysis-ik 8.19.26
```

- 索引是派生数据：启动时按 `chunks` 与 ES 的 ready 切片数对账，不一致就按 PG 全量重建
- 镜像定义在 `docker/elasticsearch/`：ES 8.19.26 + IK 8.19.26，版本必须一致；`compose.yaml` 里的 Kibana 也要跟着改
- 词典在 `docker/elasticsearch/custom.dic`，加词后 `docker compose build elasticsearch`
- 只绑 `127.0.0.1:9200`，堆内存 512m

### Kibana（可选，ES 可视化调试）

ES 的 JDBC 入口属于白金许可，basic 许可下 WebStorm 数据库工具连不上，报：

```
Failed to retrieve table types. current license is non-compliant for [jdbc].
```

看索引和文档改用 Kibana（走 REST，basic 许可即可）。它挂在 `viz` profile 下，
`docker compose up -d` 不会带起它，需要时显式指定服务名：

```bash
docker compose up -d --wait kibana   # 首次拉镜像约 2.3GB，启动约 1 分钟
open http://127.0.0.1:5601           # Dev Tools 里可直接跑 _sql、DSL
```

- 版本固定 8.19.26，与 ES 一致；`ELASTICSEARCH_HOSTS` 指容器内网
- saved objects 存在 ES 的 `.kibana*` 索引里（另有 `.internal.*`），没有独立数据卷，`docker compose down -v` 会一并清掉
- 只绑 `127.0.0.1:5601`，堆上限 2g

## 二、启动

三个终端：

```bash
# 1. API（首次自动建表）
cd backend
cp .env.example .env      # 没有 key 时保持 stub，见下文
uv sync
uv run uvicorn kb.main:app --reload --port 8000

# 2. 解析 worker
cd backend
uv run arq kb.worker.WorkerSettings

# 3. 前端（http://localhost:5173）
cd "$(git rev-parse --show-toplevel)"
pnpm install
pnpm --dir web dev
```

前端页面：`/chat` 问答（左侧会话边栏可收起，会话写回 URL，可刷新恢复）、`/search` 直接检索文档切片
（结果按文档合并、关键词高亮）、
`/documents` 文档管理、`/memories` 长期记忆。旧的 `/conversations` 会跳到问答页，会话列表已并入侧栏。

消息里直接贴链接时会读取该页面（不走搜索）；内网地址会被拒绝。

## 三、没有 API key 也能跑通

`.env` 默认是 stub 模式：

- `EMBEDDING_PROVIDER=stub`：字符 bigram 哈希向量，有词面相似性，够验证链路。
- `RERANK_PROVIDER=stub`：字符 bigram 重合度排序。
- `LLM_PROVIDER=stub`：返回固定提示，用于验证 SSE 与引用面板。

拿到 key 后改三个 provider 并填 key 即可，不用改代码。

## 四、接口

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | /api/documents | 上传（multipart），立即返回 202 并入队 |
| GET | /api/documents | 列表（含解析进度） |
| DELETE | /api/documents/{id} | 删除文档与切片 |
| POST | /api/documents/{id}/reprocess | 失败重试 |
| GET | /api/documents/{id}/chunks | 查看切片（调试） |
| POST | /api/chat | SSE：session → meta → token… → done |
| GET | /api/search | 直接检索切片（ES + pgvector + RRF + rerank），返回高亮词、rerank 标记与降级说明 |
| GET | /api/conversations | 会话列表（消息数、最后活动时间），q 参数只检索标题（ES） |
| PATCH | /api/conversations/{id} | 改会话标题 |
| DELETE | /api/conversations/{id} | 删除会话及其消息 |
| GET | /api/conversations/{id}/messages | 历史消息，`limit` / `before` 向上翻页 |
| GET | /api/memories | 长期记忆列表 |
| POST | /api/memories | 新增记忆 |
| PATCH | /api/memories/{id} | 改内容 / 类型 / 置顶 |
| DELETE | /api/memories/{id} | 删除记忆 |
| GET | /api/health | 依赖与 provider 状态 |

## 五、校验

```bash
cd backend && uv run ruff format --check . && uv run ruff check . && uv run pytest
cd web && pnpm lint && pnpm format && pnpm typecheck && pnpm test
```

提交时根目录 Husky + lint-staged 会先修复暂存文件：前端 Prettier / ESLint，后端 Ruff；
这只是提交前的自动修复，不能替代上面的校验命令。

改动检索、分块或提示词后，先跑一次离线评测并附前后对比（详见 `backend/evals/README.md`）：

```bash
cd backend && uv run python -m kb.evals.runner --level all
```

## 六、待补的外部配置

- `DASHSCOPE_API_KEY`：百炼 embedding + rerank
- `DEEPSEEK_API_KEY`：对话模型 + 联网搜索
- `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY`：可观测性（自托管，可选；未配置时零上报，
  部署与排障见 `docs/运维/langfuse.md`）
- 扫描件 / 图片型 PDF：`uv sync --extra ocr`，无文字层的页会自动逐页 OCR（约 15MB 模型）
- 版面与表格结构：`uv sync --extra heavy` + `PDF_PARSER=docling`（需能下载约 600MB 版面模型）

