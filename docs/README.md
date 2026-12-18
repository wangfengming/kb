# 文档索引

首次使用从[本地开发](../README.md#本地开发)启动服务，再看[核心流程](../README.md#核心流程)了解文档怎样入库、检索和参与问答。

## 架构

- [架构选型](架构/架构选型.md)涵盖技术栈、后端分层、数据流与降级策略。
- [问答检索与成本优化](架构/问答检索与成本优化.md)记录检索和上下文优化、成本基线与验证结果。
- [文本多跳](架构/文本多跳.md)说明子问题计划、工具循环与多跳评测。

## 并行后端

- [Spring Cloud 技术选型](并行后端/技术选型.md)
- [Python 与 Spring Cloud 对齐约束和实现映射](并行后端/对齐约束和实现映射.md)
- [同时启动两套前后端并对比](并行后端/同时启动和接口对比.md)
- [双后端离线评测](并行后端/评测.md)
- [双后端验收记录](并行后端/验收记录.md)

## 数据设计

- [数据设计总览](数据设计/README.md)说明 PostgreSQL、Elasticsearch、本地文件和 Redis 的分工。
- [表结构](数据设计/表结构.md)列出 PostgreSQL 表、约束与索引。
- [JSON 字段](数据设计/JSON字段.md)说明引用、轨迹、用量和记忆 ID 的结构。
- [检索索引](数据设计/检索索引.md)说明 Elasticsearch 的切片、会话和消息索引。
- [本地文件与任务队列](数据设计/本地文件与任务队列.md)说明原文件存储、任务去重与失败恢复。

## 开发与评测

- [编码规范](规范/编码规范.md)涵盖前后端分层、事务、异步与校验。
- [React 状态规范](规范/react状态规范.md)说明组件边界、状态归属与渲染控制。
- [视觉规范](规范/视觉规范.md)规定布局、组件样式和交互。
- [代码评审](skills/code-review/SKILL.md)、[前端设计](skills/frontend-design/SKILL.md)和 [Web 界面检查](skills/web-interface-guidelines/SKILL.md)提供专项检查指引。
- [离线评测](../backend/evals/README.md)说明语料、指标和回归命令。

## 运维与排障

- [Langfuse 观测](运维/langfuse.md)说明配置、调用轨迹和排障方法。
- [Elasticsearch](../README.md#elasticsearch关键词检索必需)和 [Kibana](../README.md#kibana可选es-可视化调试)的本地启动与调试步骤见项目 README。
