import { describe, expect, it } from "@jest/globals";

import { splitStream, splitTail } from "./streamMarkdown";

describe("splitStream", () => {
  it("没有空行时不切块，整段都留在尾部", () => {
    expect(splitStream("第一行\n第二行")).toEqual({
      blocks: [],
      rest: "第一行\n第二行",
      isRestInFence: false,
    });
  });

  it("空行是块边界，块自带结尾的换行", () => {
    expect(splitStream("第一段\n\n第二段\n")).toEqual({
      blocks: ["第一段\n"],
      rest: "\n第二段\n",
      isRestInFence: false,
    });
  });

  it("连续空行只切一次", () => {
    expect(splitStream("第一段\n\n\n\n第二段\n")).toEqual({
      blocks: ["第一段\n"],
      rest: "\n\n\n第二段\n",
      isRestInFence: false,
    });
  });

  it("代码围栏里的空行不切，连续多个空行也一样", () => {
    expect(splitStream("```\n甲\n\n\n\n乙\n```\n")).toEqual({
      blocks: [],
      rest: "```\n甲\n\n\n\n乙\n```\n",
      isRestInFence: false,
    });
  });

  it("围栏闭合之后恢复切块", () => {
    expect(splitStream("```js\n甲\n```\n\n段落\n")).toEqual({
      blocks: ["```js\n甲\n```\n"],
      rest: "\n段落\n",
      isRestInFence: false,
    });
  });

  it("未闭合的围栏把后面的内容一起留在尾部", () => {
    expect(splitStream("甲\n\n```js\nconst a = 1;\n\n乙\n")).toEqual({
      blocks: ["甲\n"],
      rest: "\n```js\nconst a = 1;\n\n乙\n",
      isRestInFence: true,
    });
  });

  it("波浪线围栏里的空行同样不切", () => {
    expect(splitStream("~~~\n甲\n\n乙\n~~~\n\n段落\n")).toEqual({
      blocks: ["~~~\n甲\n\n乙\n~~~\n"],
      rest: "\n段落\n",
      isRestInFence: false,
    });
  });

  it("只有更长的围栏才能关掉更长的围栏", () => {
    expect(splitStream("````\n甲\n\n```\n乙\n````\n\n段落\n")).toEqual({
      blocks: ["````\n甲\n\n```\n乙\n````\n"],
      rest: "\n段落\n",
      isRestInFence: false,
    });
  });

  it("列表里的围栏照样按围栏处理", () => {
    expect(splitStream("- 甲\n\n  ```\n  code\n\n  more\n  ```\n\n段落\n")).toEqual({
      blocks: ["- 甲\n\n  ```\n  code\n\n  more\n  ```\n"],
      rest: "\n段落\n",
      isRestInFence: false,
    });
  });

  it("松散列表的空行不切，切开就变成两个列表", () => {
    expect(splitStream("- 甲\n\n- 乙\n")).toEqual({
      blocks: [],
      rest: "- 甲\n\n- 乙\n",
      isRestInFence: false,
    });
  });

  it("段落后面另起的列表可以切", () => {
    expect(splitStream("段落\n\n- 甲\n- 乙\n")).toEqual({
      blocks: ["段落\n"],
      rest: "\n- 甲\n- 乙\n",
      isRestInFence: false,
    });
  });

  it("列表结束后的段落可以切", () => {
    expect(splitStream("- 甲\n- 乙\n\n段落\n")).toEqual({
      blocks: ["- 甲\n- 乙\n"],
      rest: "\n段落\n",
      isRestInFence: false,
    });
  });

  it("引用里的空行不切，切开会断成两个引用块", () => {
    expect(splitStream("> 甲\n\n> 乙\n")).toEqual({
      blocks: [],
      rest: "> 甲\n\n> 乙\n",
      isRestInFence: false,
    });
  });

  it("缩进代码块里的空行不切", () => {
    expect(splitStream("    a\n\n    b\n")).toEqual({
      blocks: [],
      rest: "    a\n\n    b\n",
      isRestInFence: false,
    });
  });

  it("表格与段落之间可以切", () => {
    expect(splitStream("| 甲 |\n| --- |\n| 1 |\n\n段落\n")).toEqual({
      blocks: ["| 甲 |\n| --- |\n| 1 |\n"],
      rest: "\n段落\n",
      isRestInFence: false,
    });
  });

  it("含脚注定义时整段不切，引用端不能和定义分家", () => {
    const text = "正文引用脚注[^1]。\n\n[^1]: 脚注内容。\n";
    expect(splitStream(text)).toEqual({ blocks: [], rest: text, isRestInFence: false });
  });

  it("含引用式链接定义时整段不切", () => {
    const text = "看 [文档][kb] 的说明。\n\n[kb]: https://example.com\n";
    expect(splitStream(text)).toEqual({ blocks: [], rest: text, isRestInFence: false });
  });

  it("围栏里长得像定义的代码行不算定义", () => {
    expect(splitStream("```\n[a]: b\n```\n\n段落\n")).toEqual({
      blocks: ["```\n[a]: b\n```\n"],
      rest: "\n段落\n",
      isRestInFence: false,
    });
  });

  it("任务列表不算定义，照常切块", () => {
    expect(splitStream("段落\n\n- [x] 甲\n- [ ] 乙\n")).toEqual({
      blocks: ["段落\n"],
      rest: "\n- [x] 甲\n- [ ] 乙\n",
      isRestInFence: false,
    });
  });

  it("CRLF 文本同样能切", () => {
    expect(splitStream("甲\r\n\r\n乙\r\n")).toEqual({
      blocks: ["甲\r\n"],
      rest: "\r\n乙\r\n",
      isRestInFence: false,
    });
  });

  it("切块只搬不丢，拼回去等于原文", () => {
    const samples = [
      "",
      "单段",
      "# 标题\n\n正文\n\n- 甲\n- 乙\n\n```js\ncode\n```\n\n尾段",
      "| 甲 | 乙 |\n| --- | --- |\n| 1 | 2 |\n\n> 引用\n\n结尾",
      "- 甲\n\n  - 子项\n\n黄金",
    ];
    for (const sample of samples) {
      const { blocks, rest } = splitStream(sample);
      expect(blocks.join("") + rest).toBe(sample);
    }
  });
});

describe("splitTail", () => {
  it("没有换行时全部作为最后一行", () => {
    expect(splitTail("未写完的一行", false)).toEqual({ head: "", line: "未写完的一行" });
  });

  it("最后一行单独拆出来，其余作为头部", () => {
    expect(splitTail("第一行\n第二行", false)).toEqual({ head: "第一行\n", line: "第二行" });
  });

  it("以换行结尾时最后一行是空的", () => {
    expect(splitTail("第一行\n第二行\n", false)).toEqual({ head: "第一行\n第二行\n", line: "" });
  });

  it("停在代码围栏里时不拆，整段按字面量交给 markdown", () => {
    expect(splitTail("```ts\nconst a = 1;", true)).toEqual({ head: "```ts\nconst a = 1;", line: "" });
  });
});
