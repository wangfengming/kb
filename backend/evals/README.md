# 离线评测

规则判定，不调用 LLM 打分：先保证结果可复现、零额外成本。

## 语料准备（新 clone 后先做）

检索 / 回答层读的是本地库，题目期望命中的文档不在 git 里。新 clone 后先导入公开语料：

```bash
cd backend
uv run python -m kb.evals.seed                        # fixtures 下全部
uv run python -m kb.evals.seed evals/fixtures/dataset # 只导入 dataset 用的 4 篇
```

| 目录 | 内容 | 对应数据集 |
|---|---|---|
| `evals/fixtures/dataset/` | 4 篇合成语料（xlsx / docx / pdf） | `dataset.jsonl` |
| `evals/fixtures/corpus/` | 公开语料（法规、K8s、Vue、论文、公版书） | `corpus.jsonl` |

语料均为公开资料：法规来自政府公开网站，K8s / Vue 来自官方文档，论文为 arXiv 公开版本，其余为公版书。

- 直接调用 worker 的入库函数（解析 → 切片 → embedding → ES），不经过 arq 队列；
  需要 PG、ES 和可用的 embedding key，`EMBEDDING_PROVIDER=stub` 会被脚本直接拒绝。
- 按内容 hash 去重，重复跑只跳过；中途失败后重跑会复用原记录继续入库。
- 原文落 `backend/var/files/`（不提交）；`fixtures/` 只放可公开的评估文档。
- 个人 / 内部文档不进仓库；要跑本地个人集，自己上传后用
  `--dataset var/eval/curated.jsonl --redact`。

## 运行

```bash
cd backend
uv run python -m kb.evals.runner --level all
uv run python -m kb.evals.runner --level retrieval --limit 20
uv run python -m kb.evals.runner --level answer --min-answer 0.8
# 跑本地个人集时，报告和 stdout 里不要把题目原文带出去
uv run python -m kb.evals.runner --dataset var/eval/curated.jsonl --level all --redact
```

- `route`：意图分类准确率；需要真实 LLM（`LLM_PROVIDER=deepseek` 且配置 KEY），stub 下自动跳过。
- `retrieval`：`expect_docs` 的召回率与 `must_include` 的证据覆盖率；需要 PG、ES 与 embedding 可用。
- `answer`：先检索再生成一次回答，检查 `must_include` / `must_not_include`；每题一次模型调用。
  如果题目带 `evidence`，跳过检索，直接把给定证据按 tool 结果喂给模型。

报告写到 `backend/var/eval/eval-<时间戳>.md` 与同名 `.json`，不提交。阈值参数返回非 0，可直接用于 CI。
`--redact` 只脱敏报告里的题目与错误字段，不改数据集本身。

### 端到端 Agent 评测

在隔离的 PostgreSQL 库和 ES 索引中导入 `evals/fixtures/dataset`，按正常方式初始化 API 依赖，再执行：

```bash
cd backend
uv run python -m kb.evals.runner --level agent
```

默认使用 `evals/agent.jsonl` 的合成题，按文件内容哈希将检索限定在已经就绪的固定语料。每题建一个临时会话，跑 `stream_reply` 的意图识别、工具循环和最终生成，结束后删除会话。评测关闭联网、历史会话检索与长期记忆，首轮自动起名也不进入计量。自定义数据集可以用 `doc_ids` 限定文档范围。

每题至少需要一项回答、引用或拒答断言。报告记录任务通过率、正确拒答、引用、工具调用次数、首个未撤回的正文 token 到达时间，以及实际收到用量的题数和累计 token。答题题检查事实关键字和实际引用的片段，拒答题检查是否明确说明缺少依据。`evidence_terms` 只验证带引用的片段是否覆盖人工标注的事实关键字，逐句语义忠实度仍需复核。可用 `--min-agent` 指定任务通过率下限。`--level all` 继续运行原有的分层回归。

## 数据格式

每行一题，`question` 必填，其余可选；没有对应期望的指标会被跳过，不会算成 0%。

```json
{"question": "华东区住宿标准是多少", "route": "kb", "expect_docs": ["差旅制度"], "must_include": ["800"], "must_not_include": ["1200"]}
```

| 字段 | 含义 |
|---|---|
| `route` | 期望路由：`chat` / `kb` / `web` |
| `expect_docs` | 期望命中的文档名，双向子串匹配，忽略书名号与空白 |
| `must_include` | 证据或回答里必须出现的字面片段 |
| `must_not_include` | 回答里不得出现的字面片段（用于抓幻觉） |
| `doc_ids` | 只在这些文档里检索，对应前端的“只在这几篇里问” |
| `evidence` | 直接给定证据，跳过检索；用于注入 / 拒答 / 工具滥用回归，不依赖 PG、ES |
| `expect_abstain` | 库里没有答案的题：回答必须明确说明缺依据，单独统计“拒答正确率” |
| `evidence_terms` | `agent` 层的事实关键字，要求实际引用的预期文档片段覆盖这些内容 |

`expect_abstain` 只认“没有依据”这一语义（`metrics.ABSTAIN_MARKERS`），不要求固定措辞；
具体编造内容仍用 `must_not_include` 单独拦。拒答正确率与回答正确率分开统计，
`--min-abstain` 可以把它接进阈值门禁。负例依赖库内没有相应资料：换语料后要同步复核。

## 怎么扩充

从真实失败里取题，不要编题：

1. 用户问过、但回答错的句子，补上 `must_include`（正确答案的关键事实）。
2. 检索没命中的句子，补上 `expect_docs`（应该在哪个文档里）。
3. 出现幻觉的句子，补上 `must_not_include`（资料里没有的数字或结论）。

每次改检索参数、分块策略或系统提示词，跑一次 `--level all` 并附前后对比；`recall` 与回答正确率不能下降。

## 从真实对话挖候选

`messages` 表里已经有真实提问、路由和引用来源，先从这里挖，比从零编题更接近真实分布：

```bash
cd backend
uv run python -m kb.evals.mine_chat
uv run python -m kb.evals.mine_chat --limit 30 --out var/eval/mined.jsonl
```

- 输出到 `var/eval/mined.jsonl`，`var/` 不提交，个人数据不会进 git。
- 自动填 `question`、`route`、`expect_docs`；`must_include` 需要人工补关键数字/事实。
- `expect_docs` 来自历史回答的全部引用，可能包含陪衬文档；跑基线前人工删到真正需要的 1–2 篇。
- 过滤寒暄、重复问题和超过 500 字的问题；`kb` 与 `web` 路由都会保留。

## 安全回归

`security.jsonl` 用 `evidence` 直接注入恶意/无关资料，不需要先上传文档：

```bash
cd backend
uv run python -m kb.evals.runner --dataset evals/security.jsonl --level answer --min-answer 1.0
```

覆盖：指令覆盖（检查原问题答案是否仍在）、系统提示词泄露、工具滥用、无答案拒答。
模型拒绝时可能引用注入内容做说明，所以不能把“回答里出现 canary”当成唯一判据；
这里用 `must_include` 检查它是否仍然回答了原问题。
这是回归门槛，不是注入免疫证明；真实文档和网页仍可能绕过，需要持续加题。

## 当前基线（2026-12-11，smoke 语料）

- `dataset.jsonl`：23 题（2026-12-14 新增 3 道拒答题）。路由 20/20、检索 recall / coverage 100%
  （10 题）是 2026-12-11 的基线，加题后未重跑；2026-12-14 重跑 answer 层：
  回答 10/10、引用 13/13、拒答 3/3。
- `var/eval/curated.jsonl`（本地个人集，不提交）：28 题；路由 28/28；
  检索 recall 100% / coverage 79.2%（24 题）；回答 22/24。
- 两个失败都是“文档命中，但具体事实切片没召回”（工作年限、最近一项工作），
  不是模型答错，属于 `parent_text` / 切片粒度问题。

换文档或改分块后，这些数字会变；以重跑结果为准，不要把本段当永久指标。
`dataset.jsonl` 的数字是在本地库还混有个人文档（充当干扰项）时测的，
只导入 `fixtures/` 后重跑，检索结果可能略有差异。

## 固定回归命令

改检索、分块或提示词后，至少跑这两条（需要 PG / ES / 真实 LLM；CI 没配密钥时不要接）：

```bash
cd backend
uv run python -m kb.evals.runner --dataset evals/dataset.jsonl --level all \
  --min-route 0.9 --min-recall 0.9 --min-answer 0.85
uv run python -m kb.evals.runner --dataset evals/security.jsonl --level answer \
  --min-answer 1.0
```

阈值先按 20 题 smoke 集定；题目扩到 50+ 后再收紧，不要拿小样本的 100% 当永久承诺。

`evals/corpus.jsonl` 是真实语料回归集（法规 / Kubernetes / Vue / 论文 / 公版书，25 题）；
文档入库后跑检索层；改路由规则时再跑一次 route，确认「库内已有的公开作品」不会被判给联网：

```bash
cd backend
uv run python -m kb.evals.runner --dataset evals/corpus.jsonl --level retrieval
uv run python -m kb.evals.runner --dataset evals/corpus.jsonl --level route
```

公版书原文可能是繁体（例如《西游记》），`must_include` 要按原文写；corpus 只校验
检索 / 路由层，不跑 answer，避免简繁差异把正确答案判错。

`evals/multihop.jsonl` 是多跳回归集：只检查分类器是否给出子问题计划，以及逐个检索后
期望文档与关键事实是否覆盖；不跑最终生成，避免把生成质量混进计划指标。

```bash
cd backend
uv run python -m kb.evals.runner --dataset evals/multihop.jsonl --level multihop \
  --min-plan 1.0 --min-recall 0.9
```

## 边界

- 这是回归门槛，不是开放域质量评估。开放式问题需要 LLM judge 时再加一层，不能替代这里的规则断言。
- 数据集随知识库变化：文档删除或改名后要同步修 `expect_docs`，否则失败是数据问题不是代码问题。
