---
name: web-interface-guidelines
description: Vercel Web Interface Guidelines 的可执行版。构建或评审任何 Web 界面时使用，逐条检查键盘可达性、焦点管理、命中区域、表单、加载与空态、动效、性能与国际化。
---

# Web Interface Guidelines

来源：https://github.com/vercel-labs/web-interface-guidelines（MIT，见同目录 LICENSE）。
原文在 `references/guidelines.md`，共 156 行 MUST / SHOULD / NEVER 条目。

## 使用方式

1. 动手写或改界面前，先读 `references/guidelines.md`。
2. 交付前按下面的高优先级自查，命中项写清文件、元素与修法。
3. 与仓库 `docs/规范/react状态规范.md` 冲突时以仓库规范为准；这份补的是交互与可访问性。

## 高优先级（每次都要过）

- 键盘：全流程可键盘操作；`:focus-visible` 焦点环不被 sticky 元素或浮层遮挡；弹窗做焦点捕获与归还。
- 命中区域：≥24px，移动端 ≥44px；视觉小于该值时扩大点击区。
- 移动端输入框字号 ≥16px，避免 iOS 聚焦自动放大；禁止禁用浏览器缩放。
- 破坏性操作：二次确认或提供撤销窗口。
- 加载态：延迟出现（约 150–300ms）+ 最短展示（约 300–500ms）；按钮加载时保留原文案。
- 空态：说明发生了什么、下一步做什么，不要只写“暂无数据”。
- 异步结果与校验：用 `aria-live="polite"` 播报。
- 导航用 `<a>` / `<Link>`，不要用 button 或 div 冒充。
- 动效尊重 `prefers-reduced-motion`；优先 CSS，避免主线程 JS 动画。
- 可深链的状态（筛选、分页、展开面板）放进 URL。
- 模态与抽屉设 `overscroll-behavior: contain`。

## 评审输出

按「问题 → 位置（文件/元素）→ 对应条目 → 修法」四段写。只报会改变决策的问题，纯风格偏好不报。

