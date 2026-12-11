/** 流式文本的稳定前缀与尾部。

 稳定的定义是"最后一行已经写完"，所以只解析到最后一个换行。
 尾部按纯文本渲染，避免未闭合的强调、表格在 DOM 里来回抖。
 */
export function splitStream(text: string): { stable: string; tail: string } {
  const cut = text.lastIndexOf("\n");
  if (cut < 0) return { stable: "", tail: text };
  return { stable: text.slice(0, cut + 1), tail: text.slice(cut + 1) };
}
