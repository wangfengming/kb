import { describe, expect, it } from "@jest/globals";

import { splitStream } from "./streamMarkdown";

describe("splitStream", () => {
  it("没有换行时全部作为尾部，按纯文本渲染", () => {
    expect(splitStream("未写完的一行")).toEqual({ stable: "", tail: "未写完的一行" });
  });

  it("已换行的部分是稳定前缀，最后一行继续作为尾部", () => {
    expect(splitStream("第一行\n第二行")).toEqual({ stable: "第一行\n", tail: "第二行" });
  });

  it("以换行结尾时尾部为空，全文进入稳定前缀", () => {
    expect(splitStream("第一行\n第二行\n")).toEqual({ stable: "第一行\n第二行\n", tail: "" });
  });
});
