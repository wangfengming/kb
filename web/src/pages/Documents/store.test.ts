import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, jest } from "@jest/globals";

import { deleteDocument, listDocuments, reprocessDocument, uploadDocument } from "@/api/client";
import type { Doc } from "@/api/types";

import { refreshDocuments, reprocessDocuments, removeDocument, toggleSelect, uploadFiles, useDocuments } from "./store";

jest.mock("@/api/client", () => ({
  deleteDocument: jest.fn(),
  listDocuments: jest.fn(),
  reprocessDocument: jest.fn(),
  uploadDocument: jest.fn(),
}));

const deleteMock = jest.mocked(deleteDocument);
const listMock = jest.mocked(listDocuments);
const reprocessMock = jest.mocked(reprocessDocument);
const uploadMock = jest.mocked(uploadDocument);

function makeDoc(id: string, status: Doc["status"] = "ready"): Doc {
  return {
    id,
    name: `${id}.pdf`,
    mime: "application/pdf",
    size_bytes: 1024,
    status,
    progress: status === "ready" ? 100 : 10,
    error: null,
    page_count: 2,
    ocr_pages: 0,
    embedding_model: "bge-m3",
    embedding_dim: 1024,
    created_at: "2026-12-10T10:00:00Z",
    updated_at: "2026-12-10T10:00:00Z",
  };
}

function uploadFile(name: string): File {
  return new File(["内容"], `${name}.pdf`, { type: "application/pdf" });
}

/** finally 里的 pump 与 refreshDocuments 都靠微任务排队，逐步放行 */
async function flushAsync(): Promise<void> {
  for (let round = 0; round < 10; round += 1) {
    await Promise.resolve();
  }
}

describe("Documents store", () => {
  beforeEach(() => {
    jest.resetAllMocks();
    jest.useFakeTimers();
  });

  afterEach(() => {
    cleanup();
    jest.useRealTimers();
  });

  it("上传并发不超过 3，完成一个补一个，临时项最终清空", async () => {
    const serverDocs: Doc[] = [];
    const finishUploads: ((doc: Doc) => void)[] = [];
    let active = 0;
    let maxActive = 0;
    listMock.mockImplementation(async () => [...serverDocs]);
    for (let index = 0; index < 5; index += 1) {
      uploadMock.mockImplementationOnce(async () => {
        active += 1;
        maxActive = Math.max(maxActive, active);
        return new Promise<Doc>((resolve) => {
          finishUploads.push((doc: Doc) => {
            active -= 1;
            serverDocs.push(doc);
            resolve(doc);
          });
        });
      });
    }

    const { result } = renderHook(() => useDocuments());
    act(() => {
      uploadFiles(["a", "b", "c", "d", "e"].map(uploadFile));
    });

    expect(finishUploads).toHaveLength(3);

    for (let index = 0; index < 5; index += 1) {
      await act(async () => {
        finishUploads[index](makeDoc(`doc-${index}`));
        await flushAsync();
      });
    }

    expect(maxActive).toBe(3);
    expect(result.current.order).toEqual(["doc-0", "doc-1", "doc-2", "doc-3", "doc-4"]);
    expect(result.current.order.some((id) => id.startsWith("upload-"))).toBe(false);
    expect(result.current.uploading).toEqual({});
    expect(result.current.error).toBeNull();
  });

  it("上传进度写进临时项，完成后替换为服务端文档并清理进度", async () => {
    const serverDocs: Doc[] = [];
    let reportProgress!: (percent: number) => void;
    let finishUpload!: (doc: Doc) => void;
    listMock.mockImplementation(async () => [...serverDocs]);
    uploadMock.mockImplementationOnce(async (_file, onProgress) => {
      reportProgress = onProgress;
      return new Promise<Doc>((resolve) => {
        finishUpload = (doc: Doc) => {
          serverDocs.push(doc);
          resolve(doc);
        };
      });
    });

    const { result } = renderHook(() => useDocuments());
    act(() => {
      uploadFiles([uploadFile("manual")]);
    });
    expect(result.current.order.some((id) => id.startsWith("upload-"))).toBe(true);
    expect(Object.values(result.current.uploading)).toEqual([0]);

    act(() => {
      reportProgress(40);
    });
    expect(Object.values(result.current.uploading)).toEqual([40]);

    await act(async () => {
      finishUpload(makeDoc("doc-manual"));
      await flushAsync();
    });

    expect(result.current.order).toContain("doc-manual");
    expect(result.current.order.some((id) => id.startsWith("upload-"))).toBe(false);
    expect(result.current.uploading).toEqual({});
  });

  it("上传失败时移除临时项并展示错误，不清空其他文档", async () => {
    const existing = makeDoc("doc-existing");
    listMock.mockResolvedValue([existing]);
    uploadMock.mockRejectedValueOnce(new Error("格式不支持"));

    const { result } = renderHook(() => useDocuments());
    await act(async () => {
      uploadFiles([uploadFile("bad")]);
      await flushAsync();
    });

    expect(result.current.error).toBe("格式不支持");
    expect(result.current.order).toEqual(["doc-existing"]);
    expect(result.current.uploading).toEqual({});
  });

  it("删除先本地移除，成功后提示并自动消失，失败时回列表并提示错误", async () => {
    const doc = makeDoc("doc-remove");
    listMock.mockResolvedValue([doc]);
    const { result } = renderHook(() => useDocuments());
    await act(async () => {
      refreshDocuments();
      await flushAsync();
    });
    expect(result.current.order).toContain("doc-remove");

    deleteMock.mockResolvedValueOnce(undefined);
    act(() => {
      removeDocument("doc-remove");
    });
    expect(result.current.order).not.toContain("doc-remove");

    await act(async () => {
      await flushAsync();
    });
    expect(result.current.notice).toBe("已删除");

    await act(async () => {
      jest.advanceTimersByTime(4000);
      await flushAsync();
    });
    expect(result.current.notice).toBeNull();

    deleteMock.mockRejectedValueOnce(new Error("boom"));
    await act(async () => {
      removeDocument("doc-remove");
      await flushAsync();
    });
    expect(result.current.error).toBe("删除失败");
    expect(result.current.order).toContain("doc-remove");
  });

  it("重新处理成功清空选择并提示，失败保留选择并展示错误", async () => {
    const doc = makeDoc("doc-reprocess");
    listMock.mockResolvedValue([doc]);
    const { result } = renderHook(() => useDocuments());
    await act(async () => {
      refreshDocuments();
      await flushAsync();
    });

    act(() => {
      toggleSelect("doc-reprocess");
    });
    expect(result.current.selected).toEqual(["doc-reprocess"]);

    reprocessMock.mockResolvedValueOnce(undefined);
    await act(async () => {
      await reprocessDocuments(["doc-reprocess"]);
      await flushAsync();
    });
    expect(result.current.selected).toEqual([]);
    expect(result.current.notice).toBe("已重新入队 1 个文档");
    expect(reprocessMock.mock.calls[0][0]).toBe("doc-reprocess");

    await act(async () => {
      jest.advanceTimersByTime(4000);
      await flushAsync();
    });

    act(() => {
      toggleSelect("doc-reprocess");
    });
    reprocessMock.mockRejectedValueOnce(new Error("boom"));
    await act(async () => {
      await reprocessDocuments(["doc-reprocess"]);
      await flushAsync();
    });
    expect(result.current.selected).toEqual(["doc-reprocess"]);
    expect(result.current.error).toBe("boom");
  });

  it("有非终态文档时启动轮询，全部到终态后停止", async () => {
    const serverDocs: Doc[] = [makeDoc("doc-poll", "parsing")];
    listMock.mockImplementation(async () => [...serverDocs]);
    uploadMock.mockImplementationOnce(async () => makeDoc("doc-poll", "parsing"));

    const { result } = renderHook(() => useDocuments());
    await act(async () => {
      uploadFiles([uploadFile("poll")]);
      await flushAsync();
    });
    expect(listMock).toHaveBeenCalledTimes(1);
    expect(result.current.items["doc-poll"].status).toBe("parsing");

    serverDocs[0] = makeDoc("doc-poll", "ready");
    await act(async () => {
      jest.advanceTimersByTime(2000);
      await flushAsync();
    });
    expect(listMock).toHaveBeenCalledTimes(2);
    expect(result.current.items["doc-poll"].status).toBe("ready");

    await act(async () => {
      jest.advanceTimersByTime(4000);
      await flushAsync();
    });
    expect(listMock).toHaveBeenCalledTimes(2);
  });

  it("订阅者全部退出后，即使还有非终态文档也不再定时轮询", async () => {
    const serverDocs: Doc[] = [makeDoc("doc-idle", "parsing")];
    listMock.mockImplementation(async () => [...serverDocs]);
    const { unmount } = renderHook(() => useDocuments());
    await act(async () => {
      refreshDocuments();
      await flushAsync();
    });
    expect(listMock).toHaveBeenCalledTimes(1);

    unmount();
    await act(async () => {
      jest.advanceTimersByTime(4000);
      await flushAsync();
    });
    expect(listMock).toHaveBeenCalledTimes(1);
  });
});
