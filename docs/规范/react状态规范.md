# React 组件与状态规范

> **定位**：[`编码规范.md`](编码规范.md) 是总纲，本篇把组件设计、props、状态归属、重渲染展开成可逐条对照的判据。
> 冲突时以 `编码规范.md` 为准。

## 零、先看这条因果链

```
props 少、且不含派生值
      ↓  少，才可能每一项都稳定
props 引用稳定（回调签名带 id / 常量提到组件外）
      ↓  稳定，memo 才比得过
memo 生效
      ↓  生效，才谈得上父重渲染不穿透到叶子
重渲染止步于叶子边界
```

断在哪一环，后面全废。本项目**不启用 React Compiler**，这条链上的每一环都靠手写。

## 一、props 尽可能少

### 1.1 能推导的，不传

判据：**这个 prop 是不是 `f(已有 prop)`？**是就删掉，在组件里算。

```tsx
// ✗ statusText、canDelete 都能从 doc 推出来
<DocRow doc={doc} statusText={label(doc.status)} canDelete={doc.status !== "parsing"} />
// ✓
<DocRow doc={doc} />
```

推导会在多处重复时，提成 hook 或模块函数，而不是提成 prop。

### 1.2 能从 store 取的，不传（有前提）

⚠️ 只有取到的是**稳定的窄值**（标量，或引用稳定的派生）时才不传。
若订阅到的是整份列表对象（每次轮询整体换引用），订阅和从 props 拿一样会重渲染，此时 props 更好：
粒度由父控制，还能被 `memo` 挡住。

### 1.3 别为了少而少

跨组件瞬态数据与回调照常走 props。判据：少一个 prop 的收益，是否大于读者要跳两层才知道值从哪来的代价。

## 二、状态归属：state / ref / store / 下沉

| 情况 | 放哪 |
|---|---|
| 服务端数据（文档列表、消息历史） | **模块级 store** + `useSyncExternalStore`，见 §三 |
| 需要定时刷新的列表数据（文档列表解析进度） | 同上，**定时器归 store**，随订阅者数起停 |
| 单条资源轮询（文档详情解析进度） | 组件 `useEffect` + 递归 `setTimeout`，终态后停止 |
| 流式 token | 独立 `stream.ts` store：模块级 buffer + 40ms 批量 flush，**不进会话 store**，见 §五 |
| 只在组件内使用的表单草稿、输入框内容 | 组件 `useState` |
| 只用于判断分支的标志（是否在拖拽、是否已发过请求） | `useRef`（变化不产生可见输出，用 state 就是白重渲染） |
| 父要控制但不依赖其值（滚动到引用、聚焦输入框） | `ref` + `useImperativeHandle`；React 19 直接 `ref` 进 props |
| 父依赖且参与渲染 | 父组件 `useState` |
| 跨页常量、无状态服务函数 | 模块直接 import，不走 props |

### 2.1 父不关注 → 下沉

状态留在父再当 prop 传下去，等于把父的重渲染绑到子身上；下沉后父重渲染不改变子的 props，`memo` 才挡得住。

## 三、模块级 store 的三条铁律

store 统一由 `utils/emitter.ts` 的 `createEmitter()` + `useSyncExternalStore` 组成，不引入 zustand / TanStack Query。

`createEmitter<T>()` 默认 `T = void`（只通知）。需要在通知里带数据时声明载荷类型，
例如 `createEmitter<string>()` 后 `export const onCreated = created.subscribe`；
**不要在模块里另开 `Set` 或存 `lastValue` 变量绕过它**——那会变成第二套订阅机制。

### 3.1 快照必须是稳定引用

`useSyncExternalStore` 用 `Object.is` 比较 `getSnapshot()` 的返回值。**每次新建对象会抛
`The result of getSnapshot should be cached` 并进入渲染死循环。**

```ts
let state: DocumentsState = { items: {}, order: [] };

/** 内容不变就返回同一个对象；绝不在 read 里 map / filter 出新对象 */
const read = () => state;

function commit(next: DocumentsState): void {
  state = next;
  changes.emit();
  schedule();
}
```

### 3.2 定时器归 store，随订阅者数起停

`createEmitter().size` 是生命周期信号：第一个订阅者出现且还有非终态数据时启动轮询，
最后一个退订时停止。
页面不需要写任何 `useEffect` 起停定时器；多个订阅者共享同一个定时器。

```ts
const hasInFlight = () =>
  state.order.some((id) => !TERMINAL.has(state.items[id].status));

function schedule(): void {
  const shouldPoll = changes.size > 0 && hasInFlight();
  if (shouldPoll && timer === null) timer = setInterval(poll, POLL_MS);
  if (!shouldPoll && timer !== null) {
    clearInterval(timer);
    timer = null;
  }
}
```

### 3.3 写入只走 commit

任何修改（轮询回填、乐观插入、删除）都构造新 state 后调 `commit`：整体换引用 + 通知 + 重排定时器。
不要在事件回调里原地改 `state.items[id]`——引用没变，`useSyncExternalStore` 不会通知。

### 3.4 粒度

整份 state 换引用会让所有消费者重渲染。文档列表用行组件 `memo` + 必要时虚拟滚动即可；
真要按 id 细粒度再上 `useSyncExternalStoreWithSelector`，现在不需要。

## 四、轮询

- 文档列表用 `setInterval`（2s）随 store 订阅者起停；单条资源（文档详情）用组件内递归
  `setTimeout`，状态进入终态后停止。
- 列表单次请求可能超过间隔时，应改成递归 `setTimeout`：`setInterval` 会让未返回的请求堆积。
- 后台标签页由浏览器节流；文档列表在 `visibilitychange` 恢复可见时补一次刷新。
- 单次失败不弹错，下一 tick 自然重试；当前不单独累计连续失败。
- 轮询与手动刷新会并发，请求序号必须丢弃过期响应，否则旧数据覆盖新数据。

## 五、流式 token 的处理

- **token 不进会话 store。** 它走独立的 `stream.ts` store；放进消息列表 store 会让整条消息树
  逐 token 重渲染。
- `stream.ts` 用模块级 `buffer` 累积已收文本，`setTimeout` 每 40ms 批量 flush 到流式 state；
  视觉上是匀速打字机，也不会因 token 到达抖动。
- 收到 `done` 时用完整内容 `endStream`，再把回答追加到会话 store；落库由服务端完成。
- 用户点“停止”时：abort 请求、停 flush，把已收内容定稿并标记为“已停止”，
  与服务端补写的 `stopped` 消息一致（架构文档 §3.8）。
- 切换会话或新建会话时：先递增序号再 abort，迟到的事件与收尾不得写进新会话；旧流不再补回答。
- 流式正文按空行切块：已闭合的块各自 `memo`，只有最后一块跟着 token 重解析；最后一行
  按纯文本追加，未闭合的强调与表格不会在 DOM 里来回抖。代码围栏里的换行是字面量，
  既不切块也不拆最后一行。`done` 后整段重渲染一次。

## 六、memo

### 6.1 该包哪些

- **贵的叶子**：消息气泡、文档行、检索结果、记忆行、Markdown 正文。父级每次输入、每次轮询
  都会重渲染，而它们的数据大多没变。
- **列表项**：整份 state 换引用时所有行都会重渲染；行组件 `memo` + props 稳定，才能把没变的行挡住
  （当前 `DocumentRow` / `SearchResult` / `MemoryItem` 走这条）。
- **顶层页面不包**：没有会重渲染它的父，浅比较是白付。

### 6.2 memo 生效的三个前提

1. 每个 prop 引用稳定（§七）。
2. props 少（§一）。每多一个 prop 就多一次“不等”的机会。
3. 子树里没有 `useSyncExternalStore` 订阅：`memo` **挡不住** store / context 变化造成的重渲染。

### 6.3 包之前问一句

> 这个组件会因为什么重渲染？

| 答案 | 做法 |
|---|---|
| 父重渲染，而我的数据没变 | 包，收益明确 |
| 我的 props 本来就每次变 | 别包，先修 props 设计 |
| 没人会重渲染我 | 别包 |

包了 `memo` 就在组件注释里写清为什么包，否则下一个人无法判断前提是否还成立。

## 七、useCallback / useMemo / deps

### 7.1 只在本组件用的函数不要包

`useCallback` 的收益只在“引用作为 prop 传给 `memo` 子组件”或“进入其他 hook 的 deps”时兑现。
只在本组件内调用的函数，包了只会让 deps 更难维护。

### 7.2 回调签名带 id

```tsx
// ✗ 每次渲染新建函数，memo 子组件必然重渲染
items.map((doc) => <DocRow onDelete={() => remove(doc.id)} />)
// ✓ 签名叫稳定，子组件内部拼 id
items.map((doc) => <DocRow doc={doc} onDelete={removeDoc} />)
```

### 7.3 闭包读最新值：latestRef 模式

SSE 回调、长生命周期订阅里需要读最新 state，但不想因 deps 变化重订阅时：

```tsx
const latest = useRef(handlers);
latest.current = handlers;                                  // 渲染期写入最新值
const onMessage = useCallback((m: Msg) => latest.current.receive(m), []); // 引用恒定
```

反例是把 `messages` 放进 deps：每来一条消息就重订阅一次，cleanup 还会掐断尚未结束的流。

### 7.4 deps 必须诚实

`useMemo` / `useCallback` 的 deps 要么列全，要么明确用 §7.3 的逃逸阀。
用空 deps 掩盖依赖了会变值的闭包，症状是“偶发读到上一帧的值”，比性能问题难查得多。

## 八、渲染边界与拆组件

- 拆组件的第一目的是立边界：让一处状态变化只影响它该影响的子树。流式内容、来源面板各自独立成组件。
- 子组件要有独立职责与清晰 props；只做原样转手的包装组件合回去。
- 不在渲染体内定义组件；只调用一次的 `renderX()` 直接写 JSX。
- 过多层级的条件渲染优先拆成“提前 return”的子组件，而不是在 JSX 里继续套三元。

## 九、评审对照表

| 症状 | 违反 | 改法 |
|---|---|---|
| prop 是另一个 prop 的函数 | §1.1 | 消费处就近推导；多处重复提成 hook |
| `getSnapshot` 每次返回新对象 | §3.1 | 只在 `commit` 里换引用 |
| 列表页里用 `useEffect` 起停轮询 | §3.2 | 定时器移进 store，按 `size` 起停 |
| 事件回调里原地改 store 对象 | §3.3 | 构造新 state 后 `commit` |
| 每个 token 都 `emit` 一次 | §五 | 独立 stream store + 40ms 批量 flush |
| 流结束/停止后没停 flush、没 abort | §五 | `endStream` / `stopStreaming` 里 abort、清定时器、定稿文本 |
| `memo` 子组件的回调在 `map` 里现包 | §7.2 | 回调签名带 id |
| `useCallback` 包了只在本组件用的函数 | §7.1 | 去掉 |
| 只用于判断分支的标志位用了 `useState` | §二 | 换 `useRef` |
| 子组件状态存在父里，只为偶尔调一下它 | §2.1 | 下沉；要命令式控制用 `ref` |
| 组件带了 `memo` 但 props 每次都变 | §6.2 | 先修 props 稳定性 |
| 一处输入导致整页重渲染 | §八 | 在该处立边界 + `memo` |

