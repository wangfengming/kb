## 第一性原理

从原始需求和问题本质出发，不从惯例或模板出发。

1. 不要假设我清楚自己想要什么。动机或目标不清晰时，停下来讨论。
2. 目标清晰但路径不是最短的，直接告诉我并建议更好的办法。
3. 遇到问题追根因，不打补丁。每个决策都要能回答"为什么"。
4. 输出说重点，砍掉一切不改变决策的信息。

## 语言约定

本仓库统一使用简体中文:

- **与用户的沟通输出**:所有回复、说明、总结、报告一律使用中文。
- **文档**:README、设计文档、架构说明、变更日志等一律使用中文撰写。
- **代码注释**:代码中的注释、文档字符串 (docstring)、TODO/FIXME 等一律使用中文。
- **提交信息**:git commit message 使用中文 (除非项目已有明确的其他约定)。
- **代码命名 (标识符)**:变量、函数、类名等仍遵循项目所用语言的命名惯例 (如 camelCase、snake_case),保持英文,不要翻译成中文拼音。

## 动手前必读

| 要动的东西 | 先读 |
|---|---|
| 任何代码 | `docs/规范/编码规范.md`（分层、事务、async、props、样式，评审逐条对照） |
| React 组件 / 状态 / 重渲染 | `docs/规范/react状态规范.md`（state·ref·store 归属、快照稳定、memo 判据、评审对照表） |
| 评审代码 | `docs/skills/code-review/SKILL.md`（范围、评级、输出格式、「评审并修复」、检查表、实例库）；按其中第六节的路由表决定读哪几份 `references/` |
| 前端视觉 / 界面设计 | `docs/规范/视觉规范.md`、`docs/skills/frontend-design/SKILL.md`、`docs/skills/web-interface-guidelines/SKILL.md` |
| 方案 / 技术选型 / 检索与路由 | `docs/架构/架构选型.md` |

改完代码必须校验（纯文档改动不用）：

```bash
cd backend && uv run ruff format --check . && uv run ruff check . && uv run mypy && uv run pytest
cd web && pnpm lint && pnpm format && pnpm typecheck && pnpm test
```

前端只改 `.ts` / `.tsx` 时，优先跑 `pnpm jest --findRelatedTests <本次修改的代码文件> --runInBand`；
修改 Jest 配置、共享基础设施或跨领域公共模块时跑全量 `pnpm test`。

提交时由根目录 Husky + lint-staged 自动处理暂存文件：前端先 Prettier 再 ESLint fix，后端先 Ruff format 再 Ruff check fix。自动处理完成后仍需按上面的命令完成校验，不能只依赖 pre-commit。

mypy 不进 pre-commit：只喂暂存文件会缺跨文件信息，产生假报错；按上面的命令全量跑。

只跑相关用例时说明覆盖范围，不把“相关用例”说成“全量”。

## Git 与提交

规则沿用 home-box-client，只保留与本仓库相关的部分。

### 不许擅自改 index 或历史

- 未明确要求时，不执行任何会改 Git index 或历史的命令：`git add`、`git reset`、
  `git restore --staged`、`git commit`、`git push`。
- 「明确要求」只对当次生效，不延续到下一轮。
- 工作区里可能同时有别人的改动：只动本任务涉及的文件，不顺手提交、不还原他人的改动。
- 已有暂存内容保持原样，用来区分「已有改动」和「本次改动」：
  `git diff` 看工作区、`git diff --cached` 看原有暂存。
  误操作 index 必须立即说明，不能用 `git reset` 掩盖。

### 提交信息

- 使用中文。第一行是总结，带类型前缀：
  `feat` / `fix` / `docs` / `refactor` / `test` / `chore` / `perf` / `build`。
- 需要点明影响范围时用 `type(scope): summary`，scope 用领域或目录名，
  例如 `fix(chat): 重新生成不再重复写用户消息`。
- 需要补充时最多 3 行，每行只讲一个（或一组关联的）改动，不超过 120 字；
  不写「修改了一些问题」「优化代码」这类不改变判断的话。
- 一个提交只做一件事：能独立回滚的功能点才合成一条，不把无关修复塞进同一条。

### 提交前

- 先跑本文档「动手前必读」里的校验命令，失败不提交。
- 先 `git status --short` 核对暂存清单，确认没有 `.env`、`node_modules`、
  `var/`、`dist` 之类的本地文件混进来。
- 提交后报告 hash 与涉及的文件数；没实际执行 `git push` 就不说已推送。

### 分支

- 当前仓库只有 `main`，没有 home-box-client 的 release / dev / feature 流向，
  不要照搬或自创分支流。
- 需要开分支时先问清流向，再动手；不擅自创建、合并或 cherry-pick。
