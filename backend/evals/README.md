# 离线评测

规则判定，不调用 LLM 打分：先保证结果可复现、零额外成本。

## 运行

```bash
cd backend
uv run python -m kb.evals.runner --level all
uv run python -m kb.evals.runner --level retrieval --limit 20
uv run python -m kb.evals.runner --level answer --min-answer 0.8
```

- `route`：意图分类准确率；需要真实 LLM（`LLM_PROVIDER=deepseek` 且配置 KEY），stub 下自动跳过。
- `retrieval`：`expect_docs` 的召回率与 `must_include` 的证据覆盖率；需要 PG、ES 与 embedding 可用。
- `answer`：先检索再生成一次回答，检查 `must_include` / `must_not_include`；每题一次模型调用。

报告写到 `backend/var/eval/eval-<时间戳>.md` 与同名 `.json`，不提交。阈值参数返回非 0，可直接用于 CI。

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

## 怎么扩充

从真实失败里取题，不要编题：

1. 用户问过、但回答错的句子，补上 `must_include`（正确答案的关键事实）。
2. 检索没命中的句子，补上 `expect_docs`（应该在哪个文档里）。
3. 出现幻觉的句子，补上 `must_not_include`（资料里没有的数字或结论）。

每次改检索参数、分块策略或系统提示词，跑一次 `--level all` 并附前后对比；`recall` 与回答正确率不能下降。

`evals/corpus.jsonl` 是真实语料回归集（法规 / Kubernetes / Vue / 论文 / 公版书，24 题）；
文档入库后只跑检索层：

```bash
cd backend
uv run python -m kb.evals.runner --dataset evals/corpus.jsonl --level retrieval
```

## 边界

- 这是回归门槛，不是开放域质量评估。开放式问题需要 LLM judge 时再加一层，不能替代这里的规则断言。
- 数据集随知识库变化：文档删除或改名后要同步修 `expect_docs`，否则失败是数据问题不是代码问题。
