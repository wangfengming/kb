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
| 评审代码 | `docs/skills/code-review/SKILL.md`（范围、评级、输出格式、「评审并修复」、本项目检查表） |
| 前端视觉 / 界面设计 | `docs/规范/视觉规范.md`、`docs/skills/frontend-design/SKILL.md`、`docs/skills/web-interface-guidelines/SKILL.md` |
| 方案 / 技术选型 / 检索与路由 | `docs/架构/架构选型.md` |

改完代码必须校验（纯文档改动不用）：

```bash
cd backend && uv run ruff check . && uv run pytest
cd web && pnpm build
```

前端脚本以 `web/package.json` 为准（当前只有 `dev` / `build` / `preview`，补齐 lint / typecheck 后再写进这里）。

只跑相关用例时说明覆盖范围，不把“相关用例”说成“全量”。
