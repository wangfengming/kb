import { afterEach, describe, expect, it } from "@jest/globals";

import { settleDialog, showDialog } from "./showDialog";

afterEach(() => settleDialog(false));

describe("showDialog", () => {
  it("确认后 resolve true", async () => {
    const pending = showDialog({ title: "删除文档" });
    settleDialog(true);
    await expect(pending).resolves.toBe(true);
  });

  it("取消后 resolve false", async () => {
    const pending = showDialog({ title: "删除文档" });
    settleDialog(false);
    await expect(pending).resolves.toBe(false);
  });

  it("新弹窗把上一个按取消处理，避免 Promise 悬空", async () => {
    const first = showDialog({ title: "第一个" });
    const second = showDialog({ title: "第二个" });
    await expect(first).resolves.toBe(false);
    settleDialog(true);
    await expect(second).resolves.toBe(true);
  });
});
