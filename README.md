# 知识库问答（本地开发版）

上传 PDF / Word / PPT / Excel / Markdown / TXT / CSV / HTML，异步解析入库，关键词 + 向量混合检索，Agent 对话并给出原文引用；
跨会话保留用户偏好与背景（自动抽取 + 人工维护）。

问答基于已上传文档的检索片段与引用；需要让系统回答文件内容时，先把文件上传到知识库。

架构取舍见 [docs/架构/架构选型.md](docs/架构/架构选型.md)，检索与成本优化记录见
[docs/架构/问答检索与成本优化.md](docs/架构/问答检索与成本优化.md)，编码与评审规则见
[docs/规范/编码规范.md](docs/规范/编码规范.md)。**当前只面向本地调试，不做部署。**

## 产品介绍

把散落在本地的 PDF、Word、PPT、Excel、Markdown、TXT、CSV、HTML 收进一个知识库，用自然语言提问；系统从原文里找回证据、
标出引用，并把跨会话仍然成立的身份、偏好和背景记下来。适合个人资料库、小范围制度 / 文档查询，
以及需要「答案可回溯到原文」的问答场景。

- **文档入库**：上传后异步解析、分块、向量化，列表实时显示排队、解析、向量化进度；扫描页自动尝试 OCR（需 `uv sync --extra ocr`）。
- **混合检索**：Elasticsearch 关键词（IK 分词）与 pgvector 向量并行召回，RRF 融合；候选达到重排门槛（默认 5 条）就 rerank（默认取 4 条，最多 30 条参与重排），兼顾词面命中与语义召回。
- **带引用的回答**：知识库优先，开启联网且库内没有答案时再补查；回答流式输出，思考 / 检索 / 工具步骤可展开，引用能回到文档、页码与标题路径。
- **多跳检索**：对比、多实体、跨段汇总类问题由分类器给出 2–3 个子问题，agent 逐个检索后再综合；仍缺证据会明确说明缺哪一块。
- **长期记忆**：从对话中抽取画像、偏好与背景，也可以人工增删改和置顶；下一轮对话自动注入。
- **直接检索**：不经过对话，直接查看切片级命中、相似度与关键词高亮。
- **本地优先**：文档、切片、会话与记忆落在本机 Postgres 和 `var/` 目录；模型调用可接百炼 / DeepSeek，也可全部切 stub 离线跑通链路。

### 界面

<table>
  <tr>
    <td width="50%"><a href="docs/assets/chat.png"><img src="docs/assets/chat.png" width="100%" alt="问答页：流式回答、思考轨迹与引用" /></a></td>
    <td width="50%"><a href="docs/assets/search.png"><img src="docs/assets/search.png" width="100%" alt="检索页：切片级命中与关键词高亮" /></a></td>
  </tr>
  <tr>
    <td><sub><b>问答</b>：流式回答，思考 / 检索步骤可展开，引用回到原文</sub></td>
    <td><sub><b>检索</b>：不经过对话，直接看切片命中与关键词高亮</sub></td>
  </tr>
  <tr>
    <td width="50%"><a href="docs/assets/documents.png"><img src="docs/assets/documents.png" width="100%" alt="文档页：上传与解析进度" /></a></td>
    <td width="50%"><a href="docs/assets/doc.png"><img src="docs/assets/doc.png" width="100%" alt="文档详情：按原结构还原正文" /></a></td>
  </tr>
  <tr>
    <td><sub><b>文档</b>：拖拽上传，排队 / 解析 / 向量化进度实时更新</sub></td>
    <td><sub><b>文档详情</b>：按解析出的 markdown 展示正文与元信息</sub></td>
  </tr>
  <tr>
    <td colspan="2" align="center">
      <a href="docs/assets/memories.png"><img src="docs/assets/memories.png" width="50%" alt="记忆页：画像、偏好与背景" /></a>
      <br /><sub><b>记忆</b>：自动抽取 + 人工维护，跨会话注入</sub>
    </td>
  </tr>
</table>

## 目录

按领域分目录；每个领域内固定层是 `api` / `service` / `db` / `models`，同一层只有一个模块时是文件，
满两个模块升级成包。领域独有的“种类”（如 `chat/generation/`、`documents/worker/`）单独建目录。
跨领域基础设施放 `common/`，外部模型接入放 `providers/`，检索单独放 `retrieval/`。

```
backend/
  src/kb/
    main.py             应用装配、异常映射
    worker.py           arq worker 入口
    schema.sql
    providers/
      __init__.py       门面：embed / rerank / web / chat
      http.py           共享 HTTP 客户端与重试
      embedding.py      百炼 embedding 与 query 缓存
      rerank.py         百炼 rerank
      web.py            联网搜索与域名白名单
      llm.py            DeepSeek 构造、流式事件与 token 用量
    common/
      api.py            健康检查
      config.py
      db.py             连接池与建表
      es.py             ES 客户端与通用请求（建索引、批量写、按查询删）
      redis.py          Redis 连接池
      errors.py
      models.py         ORM 基类
      observability.py  Langfuse 观测
      utils/            解析、分块、IR、存储与消息工具
    retrieval/
      api.py            检索页接口（/api/search）
      retrieval.py      关键词 + 向量召回、RRF、rerank
      es_index.py       切片索引、写路径与启动对账
    documents/
      api.py            上传 / 列表 / 删除 / 重试 / 切片 / 正文
      db.py             documents + chunks
      service.py        上传登记、查询、删除与重试
      models.py
      worker/
        ingest.py       解析 worker、阶段预算与对账
        queue.py        任务 id、投递去重与补投
    chat/
      api.py            SSE 对话、会话列表、历史与用量
      models.py         ORM：会话、消息与用量
      utils.py          提示词、事件与 token 估算
      service/          用例编排
        chat.py         主流程：路由 → 意图 → 记忆 → agent → 落库
        decisions.py    路由与记忆的规则判定（纯函数）
        conversations.py
                        会话列表与标题检索、改名、删除、起名编排
        continuation.py 续写被停止的回答
        persist.py      一轮回答的落库
        edit.py         编辑重发校验
        title.py        会话起名
        usage.py        用量记账与上下文水位
      generation/       生成链路
        agent.py        模型调用与工具循环
        tools.py        知识库 / 联网 / 读网页工具
        urltool.py      网页抓取与正文提取
        intent.py       意图分类与追问补全
        context.py      长对话摘要与历史预算
      db/               数据访问
        messages.py     messages 读写（含摘要边界）
        conversations.py
                        conversations 表、记忆与摘要状态
        continuation.py 续写读写
        conversation_index.py
                        标题与首条提问的 ES 索引、写路径与启动对账
    memory/
      api.py            记忆的列表 / 新增 / 修改 / 删除
      db.py             memories + 向量召回
      service.py        召回注入、轮次抽取、上限淘汰
      guard.py          写入守卫：区分用户事实与对助手的指令
      extract.py        抽取链（LangChain + Pydantic）
      utils.py          抽取提示词、渲染与校验
    evals/              离线评测（runner 执行、report 出报告）
  evals/               评测数据集、公开语料（fixtures/）与说明
  tests/
web/
  src/
    App.tsx / AppNav.tsx
    api/                client.ts、types.ts
    components/         Dialog / Markdown / Tooltip / icons
    utils/              emitter、format、streamMarkdown
    pages/
      Chat/{Screen.tsx, components/, conversations.ts, stream.ts, store.ts, utils.ts}
      Documents/{Screen.tsx, Detail.tsx, components/, store.ts, utils.ts}
      Search/{Screen.tsx, components/, store.ts, utils.ts}
      Memories/{Screen.tsx, components/, store.ts, utils.ts}
    styles/             tokens.css
docs/                   架构与规范
scripts/                本地环境脚本
docker/                 Elasticsearch 与 Langfuse 的镜像 / compose
```

## 一、环境

三个依赖都用 Docker：Postgres 16（pgvector）、Redis、Elasticsearch（IK 分词，关键词检索）。
另有可选的 Kibana（ES 可视化，业务不依赖）。

```bash
./scripts/setup-local.sh
```

没有 Docker Desktop 时用 Colima（Docker Desktop 对 250 人以上企业需付费订阅，Colima 不需要）：

```bash
brew install colima docker docker-compose
mkdir -p ~/.docker/cli-plugins
ln -sf "$(brew --prefix)/lib/docker/cli-plugins/docker-compose" ~/.docker/cli-plugins/docker-compose
colima start --cpu 4 --memory 8
```

- `docker` 公式只是 CLI，容器运行时由 Colima 提供；上面的软链让 `docker compose` 能找到插件
- `colima start` 默认 2 CPU / 4GiB，跑 ES + PG + Redis 偏紧，所以显式给到 4 CPU / 8GiB
- 同机装了 Docker Desktop 时，启动后确认 `docker context ls` 指向 colima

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
cp .env.example .env      # 没有 key 时把 embedding / rerank 改回 stub，见下文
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
`/documents` 文档管理（`/documents/:docId` 详情）、`/memories` 长期记忆。旧的 `/conversations`
会跳到问答页，会话列表已并入侧栏。

消息里直接贴链接时会读取该页面（不走搜索）；内网地址会被拒绝。

## 三、没有 API key 也能跑通

三个 provider 都可以切到 stub：

- `EMBEDDING_PROVIDER=stub`：字符 bigram 哈希向量，有词面相似性，够验证链路。
- `RERANK_PROVIDER=stub`：字符 bigram 重合度排序。
- `LLM_PROVIDER=stub`：返回固定提示，用于验证 SSE 与引用面板。

`config.py` 的默认值是三个 stub，不复制 `.env.example` 也能启动。复制 `.env.example` 后，
embedding / rerank 默认指向百炼（`bailian`）；没有 `DASHSCOPE_API_KEY` 时把这两个改成 `stub`，
否则会在首次检索或入库时报错。拿到 key 后把对应 provider 改成 `bailian` / `deepseek` 并填 key，
不用改代码。

## 四、接口

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | /api/documents | 上传（multipart），立即返回 202 并入队 |
| GET | /api/documents | 列表（含解析进度） |
| GET | /api/documents/{id} | 单个文档状态 |
| DELETE | /api/documents/{id} | 删除文档与切片 |
| POST | /api/documents/{id}/reprocess | 失败重试 |
| GET | /api/documents/{id}/chunks | 查看切片（调试） |
| GET | /api/documents/{id}/content | 文档正文（markdown），详情页优先用它 |
| GET | /api/documents/{id}/file | 原始文件：PDF / 图片 / 文本内联预览，其余类型下载 |
| POST | /api/chat | SSE：session → trace/meta → user → token… → done；另有 title / usage / error / retract |
| GET | /api/search | 直接检索切片（ES + pgvector + RRF + rerank），返回高亮词、rerank 标记与降级说明 |
| GET | /api/conversations | 会话列表（消息数、最后活动时间）；q 匹配标题与首条提问（ES，标题权重更高），`scope=title_and_content` 时同时搜消息正文 |
| PATCH | /api/conversations/{id} | 改会话标题 |
| DELETE | /api/conversations/{id} | 删除会话及其消息 |
| GET | /api/conversations/{id}/usage | 上下文水位与本会话累计 token |
| GET | /api/conversations/{id}/messages | 历史消息，`limit` / `before` 向上翻页 |
| GET | /api/memories | 长期记忆列表 |
| POST | /api/memories | 新增记忆 |
| PATCH | /api/memories/{id} | 改内容 / 类型 / 置顶 |
| DELETE | /api/memories/{id} | 删除记忆 |
| GET | /api/health | 数据库 / Redis 与 provider 状态 |

## 五、校验

```bash
cd backend && uv run ruff format --check . && uv run ruff check . && uv run mypy && uv run pytest
cd web && pnpm lint && pnpm format && pnpm typecheck && pnpm test
```

后端还有一条严格版：装在临时 venv 里装齐 ocr / heavy 再跑上面四条（含 OCR / docling 冒烟），
用来暴露「extra 在锁里已经装不起来」这类默认路径碰不到的问题：

```bash
./scripts/check-backend.sh
```

提交时根目录 Husky + lint-staged 会先修复暂存文件：前端 Prettier / ESLint，后端 Ruff；
这只是提交前的自动修复，不能替代上面的校验命令。

CI（`.github/workflows/ci.yml`）在 push / PR 上跑后端严格版 `./scripts/check-backend.sh` 和前端上面那条链，
前端额外多一步 `pnpm --dir web build`（覆盖 rollup 平台原生包这类只在打包时才暴露的问题）。
锁文件按公共 npm 源生成，本地 `pnpm add` 别再使用内网源，否则 tarball 地址会写回
`pnpm-lock.yaml`，GitHub runner 拉不到。

改动检索、分块或提示词后，先跑一次离线评测并附前后对比（详见 `backend/evals/README.md`）：

```bash
cd backend && uv run python -m kb.evals.seed && uv run python -m kb.evals.runner --level all
```

新 clone 先跑 `kb.evals.seed` 导入 `evals/fixtures/` 里的公开语料；脚本按内容 hash 去重，可重复执行。

## 六、待补的外部配置

- `DASHSCOPE_API_KEY`：百炼 embedding + rerank
- `DEEPSEEK_API_KEY`：对话模型 + 联网搜索
- `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY`：可观测性（自托管，可选；未配置时零上报，
  部署与排障见 `docs/运维/langfuse.md`）
- 扫描件 / 图片型 PDF：`uv sync --extra ocr`，无文字层的页会自动逐页 OCR（约 15MB 模型）
- 版面与表格结构：`uv sync --extra heavy` + `PDF_PARSER=docling`（需能下载约 600MB 版面模型）

API 与 worker 启动时会打一行 `可选依赖：OCR …；PDF 解析 …`：缺 extra 时是 warning，
扫描件按无文字处理，不会等第一份上传才报错。

