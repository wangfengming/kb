/** 代码围栏的字符与长度，用来判断围栏有没有闭合 */
interface Fence {
  marker: string;
  size: number;
}

export interface StreamChunks {
  /** 已由空行闭合的块：内容不会再变，调用方可以按块缓存渲染结果 */
  blocks: string[];
  /** 最后一个还没闭合的块，可能停在半句、半张表或者没关的代码围栏里 */
  rest: string;
  /** 尾部停在没闭合的代码围栏里：里面的换行都是字面量，不能按语法切 */
  isRestInFence: boolean;
}

/** 切块扫描的中间状态，随每行推进 */
interface ScanState {
  blocks: string[];
  /** 当前块在原文里的起点 */
  blockStart: number;
  /** 已经见过空行、等下一行定夺的切点 */
  candidate: number | null;
  fence: Fence | null;
  previousIsBlank: boolean;
  inList: boolean;
  /** 正文里出现了引用式链接或脚注定义 */
  hasDefinition: boolean;
}

const BLANK = /^[ \t]*$/;
const FENCE_OPEN = /^ {0,3}(`{3,}|~{3,})(.*)$/;
const FENCE_CLOSE = /^ {0,3}(`{3,}|~{3,})[ \t]*$/;
/** 列表项：`-`/`*`/`+` 或 `1.`/`1)`，标记后面必须是空白或行尾 */
const LIST_ITEM = /^ {0,3}(?:[-*+]|\d{1,9}[.)])(?:[ \t]|$)/;
/** 引用式链接与脚注的定义：可以落在任意块里，切开后引用端会退化成字面量 */
const DEFINITION = /^ {0,3}\[[^\]]+\]:/m;

/**
 * 把流式文本切成「已闭合的块」和「还在写的尾部」。
 *
 * 切点只取代码围栏之外的空行，并排除空行两侧属于同一容器的位置：
 * 列表项之间的空行、引用里的空行、缩进块里的空行，切开会变成两个容器，
 * 视觉上多一条列表或引用，所以这些位置一律不切。
 * 少数 HTML block（`<pre>`、注释等）按 CommonMark 能跨空行，这里不识别：
 * react-markdown 把 raw HTML 当文本渲染，切开只是多一个段落，不会出结构错误。
 */
export function splitStream(text: string): StreamChunks {
  const state: ScanState = {
    blocks: [],
    blockStart: 0,
    candidate: null,
    fence: null,
    previousIsBlank: false,
    inList: false,
    hasDefinition: false,
  };
  let cursor = 0;
  while (cursor < text.length) {
    const { line, end } = readLine(text, cursor);
    scanLine(text, cursor, line, state);
    cursor = end + 1;
  }

  const isRestInFence = state.fence !== null;
  if (state.hasDefinition) return { blocks: [], rest: text, isRestInFence };
  return { blocks: state.blocks, rest: text.slice(state.blockStart), isRestInFence };
}

/**
 * 尾部拆出最后一行按纯文本追加：这一行可能停在半截强调或半个表格行上，
 * 先别进 markdown 结构，免得它每来一个 token 就换一次块类型。
 *
 * 代码围栏里没有这种歧义，里面的内容全是字面量；照拆的话最后一行会掉到
 * 等宽块外面，字体和行高每行跳一次，所以这里整段交给 markdown。
 */
export function splitTail(rest: string, isRestInFence: boolean): { head: string; line: string } {
  if (isRestInFence) return { head: rest, line: "" };
  const cut = rest.lastIndexOf("\n");
  if (cut < 0) return { head: "", line: rest };
  return { head: rest.slice(0, cut + 1), line: rest.slice(cut + 1) };
}

/** 取 cursor 开始的一行（不含换行符），并按需去掉行尾的 \r */
function readLine(text: string, cursor: number): { line: string; end: number } {
  const newline = text.indexOf("\n", cursor);
  const end = newline < 0 ? text.length : newline;
  return { line: text.slice(cursor, end).replace(/\r$/, ""), end };
}

/** 空行只记候选切点，下一行非空时才决定落不落刀 */
function scanLine(text: string, offset: number, line: string, state: ScanState): void {
  const isBlankLine = BLANK.test(line);

  if (state.fence !== null) {
    if (isFenceClose(line, state.fence)) state.fence = null;
  } else if (isBlankLine) {
    if (state.candidate === null) state.candidate = offset;
  } else {
    if (state.candidate !== null && canStartBlock(line, state.inList)) {
      state.blocks.push(text.slice(state.blockStart, state.candidate));
      state.blockStart = state.candidate;
    }
    state.candidate = null;
    state.fence = readFence(line);
    state.inList = nextListState(line, state.inList, state.previousIsBlank);
    // 代码围栏里的同名行是正文，不算定义；这里只在不围栏的分支判断
    if (DEFINITION.test(line)) state.hasDefinition = true;
  }

  state.previousIsBlank = isBlankLine;
}

/** 空行后面这一行是否另起一个块；上一块还在同一个列表里时，插进去会拆散松散列表 */
function canStartBlock(line: string, inList: boolean): boolean {
  if (/^[ \t>]/.test(line)) return false;
  if (LIST_ITEM.test(line)) return !inList;
  return true;
}

/** 列表是否还在继续：缩进行维持原判，空行后的顶格普通行才算列表结束 */
function nextListState(line: string, inList: boolean, previousIsBlank: boolean): boolean {
  if (LIST_ITEM.test(line)) return true;
  if (/^[ \t]/.test(line)) return inList;
  return previousIsBlank ? false : inList;
}

function readFence(line: string): Fence | null {
  const match = FENCE_OPEN.exec(line);
  if (match === null) return null;
  const marker = match[1];
  // ``` 的信息串里不能再出现反引号，这种行按普通正文处理
  if (marker[0] === "`" && match[2].includes("`")) return null;
  return { marker: marker[0], size: marker.length };
}

function isFenceClose(line: string, fence: Fence): boolean {
  const match = FENCE_CLOSE.exec(line);
  if (match === null) return false;
  return match[1][0] === fence.marker && match[1].length >= fence.size;
}
