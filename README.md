# 知识库问答（本地开发版）

上传 PDF / Word / PPT / Excel / Markdown / TXT / CSV / HTML，异步解析入库，关键词 + 向量混合检索，Agent 对话并给出原文引用；
跨会话保留用户偏好与背景（自动抽取 + 人工维护）。

问答基于已上传文档的检索片段与引用；需要让系统回答文件内容时，先把文件上传到知识库。

**当前只面向本地调试。**

[界面预览](#界面预览) · [核心流程](#核心流程) · [本地启动](#本地开发) · [仓库目录](#仓库目录) · [API 接口](#api-接口) · [校验](#校验) · [文档索引](docs/README.md)

## 产品介绍

把散落在本地的 PDF、Word、PPT、Excel、Markdown、TXT、CSV、HTML 收进一个知识库，用自然语言提问；系统从原文里找回证据、
标出引用，并把跨会话仍然成立的身份、偏好和背景记下来。适合个人资料库、小范围制度 / 文档查询，
以及需要「答案可回溯到原文」的问答场景。

- **文档入库**：上传后异步解析、分块、向量化，列表实时显示排队、解析、向量化进度；扫描页自动尝试 OCR（需 `uv sync --extra ocr`）。
- **混合检索**：Elasticsearch 关键词（IK 分词）与 pgvector 向量并行召回，RRF 融合；候选达到重排门槛（默认 5 条）就 rerank（默认取 4 条，最多 30 条参与重排），兼顾词面命中与语义召回。
- **带引用的回答**：知识库模式可在证据不足时联网补查，需开启联网和知识库联网补查。回答流式输出，步骤可展开，引用能回到文档、页码与标题路径。
- **多跳检索**：对比、多实体、跨段汇总类问题可由意图模型拆成多个检索目标，生成模型按需查找并综合证据。
- **长期记忆**：可从对话中抽取画像、偏好与背景，也可人工增删改和置顶，供后续问答召回。
- **直接检索**：不经过对话，直接查看切片级命中、相似度与关键词高亮。
- **本地优先**：文档、切片、会话与记忆落在本机 Postgres 和 `var/` 目录；模型调用可接百炼 / DeepSeek，也可全部切 stub 离线跑通链路。

## 界面预览

![问答页：流式回答、思考轨迹与引用](docs/assets/chat.png)

<sub><b>问答</b>：流式回答，思考 / 检索步骤可展开，引用回到原文</sub>

![检索页：切片级命中与关键词高亮](docs/assets/search.png)

<sub><b>检索</b>：不经过对话，直接看切片命中与关键词高亮</sub>

![文档页：上传与解析进度](docs/assets/documents.png)

<sub><b>文档</b>：拖拽上传，排队 / 解析 / 向量化进度实时更新</sub>

![文档详情：按原结构还原正文](docs/assets/doc.png)

<sub><b>文档详情</b>：按解析出的 markdown 展示正文与元信息</sub>

![记忆页：画像、偏好与背景](docs/assets/memories.png)

<sub><b>记忆</b>：自动抽取 + 人工维护，跨会话注入</sub>

![问答页：历史会话检索的工具步骤与命中说明](docs/assets/search_history.png)

<sub><b>历史检索</b>：模型按需翻本会话或其他会话的原文，轨迹写明取了几条、共命中多少</sub>

<a href="docs/assets/usage.png"><img src="docs/assets/usage.png" width="55%" alt="上下文用量浮层：水位、压缩余量与累计 token" /></a>

<sub><b>上下文用量</b>：已用水位、距自动压缩的余量、本会话累计 token 与缓存命中率</sub>

## 核心流程

- 文档处理：[上传与入库](#文档上传与入库) → [混合检索](#文档混合检索)
- 问答：[主 Agent Loop](#主-agent-loop)、[意图与工具路由](#问答意图与工具路由)、[上下文压缩](#长对话自动压缩)、[长期记忆](#长期记忆)、[停止与续写](#停止生成与续写)
- 会话管理：[侧栏会话搜索](#侧栏会话搜索)

浅色备注卡片用虚线箭头指向对应节点。

### 文档上传与入库

重复上传时，已就绪或已有活跃任务的文档直接返回。自动重试沿用当前任务，手动重跑和补投会在实际重新入队前递增版本。

```mermaid
---
config:
  flowchart:
    nodeSpacing: 20
    rankSpacing: 20
    curve: linear
    padding: 10
---
flowchart TD
    Upload["上传并校验文件"] --> Hash{"内容哈希已存在？"}
    Hash -->|是| Existing{"已就绪或有活跃任务？"}
    Existing -->|是| Reuse["返回已有文档"]
    Existing -->|否| Bump["递增版本"]
    Hash -->|否| Register["保存原文件并登记为待处理"]
    Bump --> Enqueue["投递 Redis 任务"]
    Register --> Enqueue
    Enqueue -->|成功| Work["解析、切片及向量化"]
    Enqueue -->|新文档入队异常| Failed["标记失败并记录原因"]
    Work -->|失败且不再重试| Failed
    Work -->|处理成功| Version{"事务内校验入库版本"}
    Work -->|向量错误可重试| Retry["回到待处理，延迟重试"]
    Retry --> Work
    Version -->|否| Discard["丢弃本次结果"]
    Version -->|是| Save["保存正文、切片和向量<br/>标记就绪"]
    Save -->|写库失败| Failed
    Save -->|提交后可查向量| Index["同步关键词索引"]
    Index -->|成功| Ready["也可用关键词检索"]
    Index -->|重试用尽或超时| Repair["等待启动对账"]
```

**事务内校验入库版本**要求任务版本与文档当前版本一致。补投或手动重跑后，旧任务即使晚一步完成，写库时也会丢弃结果。
关键词索引同步失败时，文档保持就绪，仍可通过向量检索。
解析阶段会对需要识别的页面执行 OCR。

### 文档混合检索

检索页和问答工具共用召回链路。关键词召回与可用的向量召回并行执行，融合时只使用成功返回的候选。

```mermaid
---
config:
  flowchart:
    nodeSpacing: 20
    rankSpacing: 28
    padding: 10
---
flowchart TD
    Query["检索页查询或问答工具的检索词"] --> Vectorize["生成或复用查询向量"]
    Vectorize --> Keyword["Elasticsearch BM25 召回，回 PostgreSQL 取切片"]
    Vectorize -->|向量可用| Vector["pgvector 召回，按余弦相似度过滤"]
    Keyword --> Fuse["RRF 按排名融合，按切片去重"]
    Vector --> Fuse
    Fuse --> Candidate{"候选数量"}
    Candidate -->|无候选| Empty["返回空结果"]
    Candidate -->|达到门槛| Rerank["重排前 N 条，过滤低分"]
    Candidate -->|低于门槛| RRF["按返回上限截取 RRF 排序"]
    Rerank -->|无切片通过分数过滤| Empty
    Rerank -->|有切片通过分数过滤| Diversify["按软上限选取切片"]
    Rerank -->|超时或失败| RRF
    RRF --> Entry{"调用入口"}
    Diversify --> Entry
    Entry -->|检索页| Display["返回切片和高亮词"]
    Entry -->|问答工具| Evidence["按需补读后文，返回证据"]

    CandidateNote["使用融合去重后的条数<br/>默认门槛为 5 条"] -.-> Candidate
    classDef note fill:#fff8e6,stroke:#9a7639,color:#332812,stroke-dasharray:4 3
    class CandidateNote note
```

同文档软上限用于优先选取来自不同文档的切片。按上限挑不满时，再用剩余命中按原排名补齐。

### 主 Agent Loop

一轮问答先准备历史并确定本轮允许使用的工具，再进入生成循环。

```mermaid
---
config:
  flowchart:
    nodeSpacing: 20
    rankSpacing: 28
    padding: 10
---
flowchart TD
    Start["用户提问"] --> History["读取摘要，按需压缩"]
    History -->|压缩失败| Error["提示失败，结束本轮"]
    History -->|就绪| Recent["读取近期对话"]
    Recent --> Intent["识别意图"]
    Intent --> Route["确定本轮授权工具"]
    Route --> Context["拼装首轮上下文"]
    Context --> Model["调用生成模型"]
    Model -->|读取模型流| Stream["流式发送正文（如有）"]
    Stream -->|有推理输出| StreamTrace["推送轨迹更新"]
    Stream -->|模型流结束| Calls{"模型返回什么？"}
    Stream -->|失败或截断| ModelError["补记已返回的用量<br/>提示重试"]
    Calls -->|作答完成| Keep["保留已发送的正文"]
    Keep --> Sources["补发引用信息"]
    Sources --> Review["检查引用编号"]
    Review --> Save["保存回答与轨迹"]
    Save --> Trace["发送最终轨迹"]
    Trace --> Extra["按需发送用量与标题"]
    Extra --> Done["发送 done"]
    Calls -->|发现工具| LoadTools["追加匹配的授权工具定义"]
    LoadTools --> Draft{"已发出临时正文？"}
    Draft -->|是| RetractDraft["撤回临时正文"]
    Draft -->|否| Model
    RetractDraft -->|再次请求模型| Model
    Calls -->|调用工具| Retract["撤回本步正文（如有）"]
    Retract --> Tool["依次执行工具"]
    Tool --> KB["查知识库<br/>或读文档"]
    Tool --> SearchHistory["检索历史会话"]
    Tool --> Web["联网搜索<br/>或读网页"]
    KB --> Result["回填工具结果"]
    SearchHistory --> Result
    Web --> Result
    Result -->|本步工具执行完毕| Check["检查检索证据"]
    Check -->|进入下一步| Model

    ContextNote["Python 召回已有记忆<br/>意图模型判断是否拆题"] -.-> Context
    ModelNote["最后一步只作答"] -.-> Model
    classDef note fill:#fff8e6,stroke:#9a7639,color:#332812,stroke-dasharray:4 3
    class ContextNote,ModelNote note
```

#### 首轮上下文

按顺序拼入系统提示、已有会话摘要、预算内的近期对话原文、长期记忆、路由提示、子问题计划和本轮问题。
联网模式有明确链接时，首次生成前还会预读网页，并把结果追加到上下文。

- **长期记忆**由 Python 根据记忆开关和本轮路由安排召回。启用记忆后，普通问答会召回已有记忆，规则识别出的寒暄会跳过召回。
  召回时合并用户画像、按问题向量检索到的记忆和会话已关联的有效记忆，有可用内容就加入上下文。
  比如「用户偏好先给结论」可以影响回答的组织方式。意图模型的 `memory_candidate` 决定是否尝试后台抽取新记忆。
- **子问题计划**由意图模型判断。模型在同一次意图识别中输出 `multi_hop`，需要拆题时给出 2～3 个检索目标。
  Python 去空、去重并限制长度，至少保留两个有效子问题才算计划。当前实现中，经意图分类进入知识库路由时，
  联网不可用或已开启知识库联网补查，路由才会保留 `sub_questions`，供 Python 加入首轮上下文。
  比如「对比甲、乙两份报销制度的住宿上限」可以拆成分别查询两份制度的上限，再由生成模型调用工具并汇总。

#### 工具循环

使用官方地址时，DeepSeek Flash 默认通过 Responses API 流式生成。请求起初只声明 `tool_search`，本轮授权的候选工具名
放在历史之后。模型需要某个工具时，服务端把匹配的完整定义追加到对话尾部，并在后续请求中重放加载记录。
每个定义在本轮只加载一次。每次发现会增加一次模型往返，发现次数独立限额。
设置 `LLM_DEFERRED_TOOLS=false` 时，生成请求直接绑定本轮的工具定义。

- `search_knowledge` 混合检索知识库切片，`read_document` 读取文档正文或定位相关片段。
- `search_history` 按关键词找本会话已纳入摘要的原文或其他会话的消息，结果作为回答上下文。
- `web_search` 搜索公开网页，`read_url` 读取指定链接。网页和文档证据在同一轮统一编号。

如果模型这一步先输出正文、随后请求工具，服务端发送 `retract` 撤回本步正文，并在「模型说明」轨迹记录其开头。
每个工具依次执行，结果按预算裁剪后用调用 ID 回填，失败也会回填错误说明。
同一步工具全部完成后检查证据，按需提示补查或说明缺口。普通问答默认最多 4 个生成步骤，
多跳问答默认 5 个。最后一步只作答。Responses 路径优先追加收敛提示，模型仍请求工具时禁用工具重试。

#### 正文与轨迹

- **正文**是回答区里的文字。模型一输出正文，服务端就通过 `token` 事件发送文字片段，前端边收边显示。
  服务端读完本次模型流后才判断是否需要发现或调用工具，此时本次的正文片段已经全部发出。前端会合批刷新文字，收到 `done` 后用完整正文定稿。
- **轨迹**是回答上方可展开的「思考中」「已思考」或「已调用工具」面板里的步骤记录。它可以显示意图识别、
  模型返回的推理、工具调用及其结果摘要，还会标明正在执行的步骤和已完成步骤的耗时。
  `trace` 事件随这些步骤推进持续更新，也会在回答保存后推送最终版本。

#### 回答收尾

模型这一步结束且没有请求工具时，服务端串行补发含完整引用的 `meta`、检查编号并把异常写入轨迹、
保存回答和轨迹，再推送最终 `trace`。
回答正文、引用、轨迹和本轮问答用量在同一事务中保存。引用校验结果用于记录，用户已收到的正文原样保留。

最终轨迹发出后，服务端按需推送 `usage` 和已生成的 `title`，再发携带完整回答的 `done`，前端据此定稿。
首问起名和符合条件的记忆抽取可以与回答并发，迟到的标题还可能在 `done` 后补发。

相关实现见 [问答编排](backend/src/kb/chat/service/chat.py#L55) 和 [生成循环](backend/src/kb/chat/generation/agent.py#L93)。

### 问答意图与工具路由

规则依次检查寒暄、链接和强制联网。其余提问由模型判定意图，并在需要时补全追问、拆分子问题。
是否允许联网取决于全局开关、API key 和本轮设置。

```mermaid
flowchart TD
    Input["用户发送消息"] --> Rule{"规则命中情况"}
    Rule -->|寒暄或致谢| Chat["对话模式"]
    Rule -->|含链接或强制联网| Network{"本轮允许联网？"}
    Network -->|否| Chat
    Network -->|是| Web["联网模式"]
    Rule -->|未命中| Classify["模型判定意图"]
    Classify -->|失败| KB["知识库模式"]
    Classify -->|成功| Intent{"意图结果"}
    Intent -->|对话| Chat
    Intent -->|知识库| KB
    Intent -->|外部信息| Policy{"允许直接走联网？"}
    Policy -->|是| Web
    Policy -->|否| KB
```

意图模型判为外部信息时，本轮允许联网且知识库联网补查已关闭，才直接走联网。各路由的授权候选工具如下。

- **对话模式**可查历史会话。
- **知识库模式**可检索切片、读取文档和查历史。本轮允许联网且启用知识库联网补查时，还可搜索网页。
- **联网模式**可搜索网页和读取链接。收到明确链接时，服务端会在首次生成前预读链接。

生成模型从可用工具中决定是否调用和调用顺序。

### 长对话自动压缩

有较早消息可压缩时，通常要同时达到上下文高水位和最少新增轮数。达到硬上限时可跳过轮数限制，历史读取窗口已满时也可跳过高水位限制。
压缩保留最近几轮原文，并受单次摘要输入预算约束。模型未完成生成、摘要为空或超长、保存失败时，
保留既有摘要和消息边界，结束本轮请求。输入框上方显示「上下文压缩失败」。需要压缩的编辑重发会在压缩成功后替换旧问答。
末条提问没有回答时可点击「重试回答」。尚未落库的提问按新提问重试，通过压缩阶段后再保存。

```mermaid
---
config:
  flowchart:
    nodeSpacing: 20
    rankSpacing: 28
    padding: 10
---
flowchart TD
    Start["估算现有上下文占用"] --> Decision{"本轮需要且可以压缩？"}
    Decision -->|否| Read["读取摘要边界之后的消息原文"]
    Decision -->|是| Source["保留近期原文，选取较早的消息"]
    Source --> Summary["用旧摘要和选中的消息生成新摘要"]
    Summary -->|模型失败、摘要为空或超长| Error["返回上下文压缩失败，结束本轮"]
    Summary -->|成功| Save["保存摘要和消息边界"]
    Save -->|保存失败| Error
    Save -->|成功| Read
    Read --> Context["把摘要和近期原文一起用于本轮问答"]

    BoundaryNote["边界是最后一条<br/>被纳入摘要的消息 ID"] -.-> Save
    classDef note fill:#fff8e6,stroke:#9a7639,color:#332812,stroke-dasharray:4 3
    class BoundaryNote note
```

### 长期记忆

启用记忆时，只有意图模型判断当前消息含有值得跨会话保留的信息（`memory_candidate=true`），才会在后台抽取，
回答可以先结束。分类失败、规则短路和重新生成均跳过抽取。召回时合并画像、相关记忆和会话已记录的记忆，
并按 ID 读取当前内容。查询向量不可用时，召回最近使用的记忆。

抽取模型只为值得跨会话保留的信息生成候选。没有值得保存的信息时返回 `{"memories":[]}`，本轮抽取结束。
有候选时先检查类型和长度，并在同批次去重。写入守卫逐条判断，丢弃指令和含义不清的条目。守卫不可用时跳过整批写入。

```mermaid
---
config:
  flowchart:
    nodeSpacing: 20
    rankSpacing: 28
    padding: 10
---
flowchart TD
    Message["本轮用户消息"] --> Candidate{"满足自动抽取条件？"}
    Candidate -->|是| Extract["抽取值得保留的记忆"]
    Candidate -->|否| Skip["本轮不自动写入记忆"]
    Extract -->|返回空列表| Skip
    Extract -->|返回候选| Validate{"校验后还有候选？"}
    Validate -->|否| Skip
    Validate -->|是| Guard{"有条目通过写入守卫？"}
    Guard -->|否| Skip
    Guard -->|是| Write["新增或更新记忆，标记为自动抽取"]
    Manual["用户在记忆页新增、编辑或删除"] --> Store[("长期记忆库")]
    Write --> Store
    Next["后续对话按需召回"] --> Recall["合并召回条目与会话记忆"]
    Store --> Recall
    Recall --> Inject["把当前记忆内容作为背景注入模型上下文"]

    GuardNote["模型只放行稳定的<br/>用户事实或偏好"] -.-> Guard
    classDef note fill:#fff8e6,stroke:#9a7639,color:#332812,stroke-dasharray:4 3
    class GuardNote note
```

### 停止生成与续写

断开时，服务端关闭上游模型流。尚未进入落库时，有可见正文就后台补写半截回答和用量，否则只补记已返回的用量。
续写提交时会再次检查原消息的「已停止」状态。如果另一条请求已经完成续写，本次提交会提示刷新。

```mermaid
---
config:
  flowchart:
    nodeSpacing: 20
    rankSpacing: 28
    padding: 10
---
flowchart TD
    Stop["停止生成，断开 SSE"] --> Close["关闭上游模型流"]
    Close --> Pending{"尚未进入落库？"}
    Pending -->|否| End["结束请求"]
    Pending -->|是| Visible{"已有可见正文？"}
    Visible -->|是| Partial["后台补写半截回答和用量"]
    Visible -->|否| UsageOnly["仅补记已返回的用量"]
    Continue["点击继续生成"] --> Valid{"存在可续写的末条回答？"}
    Partial -.->|保存后可加载| Continue
    Valid -->|否| Error["提示当前回答无法继续"]
    Valid -->|是| Stream["复用原回答和引用<br/>无工具续写"]
    Stream -->|有新增正文，正常结束| Write{"提交时仍为已停止？"}
    Write -->|是| Done["追加正文，清除停止标记"]
    Write -->|否| Refresh["提示刷新后查看"]
    Stream -->|有新增正文，落库前停止| Stopped["后台追加，保留停止标记"]
    Stream -->|停止且无新增正文| UsageOnly
    Stream -->|失败、截断或无新增正文| Empty["补记已返回的用量<br/>提示重试"]
```

### 侧栏会话搜索

侧栏列表单独加载最近会话。搜索弹窗的输入为空时会清空结果，输入关键词后才执行查询。
「仅标题」在 ES 中也会匹配首条提问。「含内容」会另查消息索引，正文命中补在标题索引的结果之后。
任一 ES 查询异常时，改用 PostgreSQL 做包含匹配。两个范围都查实际标题，「含内容」还会查所有消息正文。降级结果只显示会话列表。

```mermaid
flowchart TD
    Input["在搜索弹窗输入关键词"] --> Title["用 ES 匹配标题和首条提问"]
    Title -->|成功| Mode{"搜索范围含内容？"}
    Title -->|失败| Fallback["用 PostgreSQL 按范围匹配"]
    Mode -->|是| Content["查消息索引，合并正文命中"]
    Mode -->|否| Load["按命中顺序回表"]
    Content -->|成功| Load
    Content -->|失败| Fallback
    Load --> Results["展示会话，正文命中可带片段"]
    Fallback --> List["展示会话列表"]
```

## 本地开发

### 环境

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

### 启动

需要同时运行 Python、Spring Cloud 和两份前端时，见[并行启动和接口对比](docs/并行后端/同时启动和接口对比.md)。

三个终端：

```bash
# 1. API（首次自动建表）
cd backend
cp .env.example .env      # 没有 key 时把 embedding / rerank 改回 stub，见「没有 API key 也能跑通」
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

本轮允许联网且消息命中链接规则时，系统会在生成前预读网页。

### 没有 API key 也能跑通

三个 provider 都可以切到 stub：

- `EMBEDDING_PROVIDER=stub`：字符 bigram 哈希向量，有词面相似性，够验证链路。
- `RERANK_PROVIDER=stub`：字符 bigram 重合度排序。
- `LLM_PROVIDER=stub`：返回固定提示，用于验证 SSE 与引用面板。

`config.py` 的默认值是三个 stub，不复制 `.env.example` 也能启动。复制 `.env.example` 后，
embedding / rerank 默认指向百炼（`bailian`）；没有 `DASHSCOPE_API_KEY` 时把这两个改成 `stub`，
否则会在首次检索或入库时报错。拿到 key 后把对应 provider 改成 `bailian` / `deepseek` 并填 key，
不用改代码。

### 外部服务与可选配置

- `DASHSCOPE_API_KEY`：百炼 embedding + rerank
- `DEEPSEEK_API_KEY`：对话模型 + 联网搜索
- `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY`：可观测性（自托管，可选；未配置时零上报，
  部署与排障见 `docs/运维/langfuse.md`）
- 扫描件 / 图片型 PDF：`uv sync --extra ocr`，无文字层的页会自动逐页 OCR（约 15MB 模型）
- 版面与表格结构：`uv sync --extra heavy` + `PDF_PARSER=docling`（需能下载约 600MB 版面模型）

API 与 worker 启动时会打一行 `可选依赖：OCR …；PDF 解析 …`：缺 extra 时是 warning，
扫描件按无文字处理，不会等第一份上传才报错。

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

## 仓库目录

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
      responses.py      Responses 流式适配与工具定义按需加载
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
        chat.py         主流程：压缩 → 意图与路由 → 记忆 → agent → 落库
        decisions.py    路由规则与独立问题校验
        compaction.py   自动压缩的流式轨迹与执行
        conversations.py
                        会话列表与标题检索、改名、删除、起名编排
        continuation.py 续写被停止的回答
        persist.py      一轮回答的落库
        edit.py         编辑重发校验
        title.py        会话起名
        usage.py        用量记账与上下文水位
      generation/       生成链路
        agent.py        模型调用与工具循环
        tools.py        知识库、联网与读网页工具
        history_tool.py 历史会话检索工具
        tool_trace.py   工具调用的轨迹名称
        urltool.py      网页抓取与正文提取
        intent.py       意图分类与追问补全
        context.py      长对话摘要与历史预算
      db/               数据访问
        messages.py     消息读写、历史窗口与用量记账
        conversations.py
                        conversations 表、记忆与摘要状态
        continuation.py 续写读写
        conversation_index.py
                        标题与首条提问的 ES 索引
        message_index.py      消息索引的查询与增量写入
        message_index_admin.py 消息索引的启动对账与重建
    memory/
      api.py            记忆的列表 / 新增 / 修改 / 删除
      db.py             memories + 向量召回
      service.py        召回注入、轮次抽取、上限淘汰
      guard.py          写入守卫：区分用户事实与对助手的指令
      extract.py        抽取链（LangChain + Pydantic）
      utils.py          候选解析、渲染与校验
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
docs/                   架构、数据设计、开发规范、运维与技能
scripts/                本地环境脚本
docker/                 Elasticsearch 与 Langfuse 的镜像 / compose
```

## API 接口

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

## 校验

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
