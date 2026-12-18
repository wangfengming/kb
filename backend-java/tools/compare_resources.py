"""对照健康检查、错误模型、文档和记忆接口。"""

import re
import uuid
from urllib.parse import urlencode

from compare_transport import poll


def compare_validation(cmp):
    cmp.call("健康检查", "GET", "/api/health", 200)
    cmp.call("检索缺少 q", "GET", "/api/search", 422)
    cmp.call("检索空白", "GET", "/api/search?q=%20", 400)
    cmp.call("检索 limit 越界", "GET", "/api/search?q=test&limit=99", 422)
    cmp.call(
        "接受等价整数查询参数",
        "GET",
        "/api/conversations?limit=2.0&q=" + uuid.uuid4().hex,
        200,
    )
    cmp.call("上传缺少文件", "POST", "/api/documents", 422)
    cmp.call(
        "非法记忆类型",
        "POST",
        "/api/memories",
        422,
        {"content": "一个偏好", "kind": "invalid"},
    )
    cmp.call("记忆业务校验", "POST", "/api/memories", 400, {"content": "太短"})
    cmp.call("对话不能为空", "POST", "/api/chat", 422, {"message": " "})
    cmp.call("对话布尔参数不接受空值", "POST", "/api/chat", 422, {"regenerate": None})
    malformed = cmp.each(
        "POST", ["/api/memories"] * 2, b"[]", {"content-type": "application/json"}
    )
    cmp.responses("请求体须为对象", malformed, 422)
    cmp.call(
        "编辑前置校验",
        "POST",
        "/api/chat",
        400,
        {"message": "改一下", "edit_message_id": 1},
    )
    for name, content, status, label in (
        ("unsupported.bin", b"unsupported", 415, "拒绝未知上传类型"),
        ("empty.txt", b"", 400, "拒绝空文件"),
    ):
        request, headers = multipart(
            "validation", name, content, "application/octet-stream"
        )
        cmp.responses(
            label, cmp.each("POST", ["/api/documents"] * 2, request, headers), status
        )
    missing = str(uuid.uuid4())
    cmp.call("文档不存在", "GET", f"/api/documents/{missing}", 404)
    cmp.call(
        "切片分页拒绝负数", "GET", f"/api/documents/{missing}/chunks?limit=-1", 422
    )
    cmp.call(
        "切片分页拒绝空参数", "GET", f"/api/documents/{missing}/chunks?offset=", 422
    )
    cmp.call("会话用量不存在", "GET", f"/api/conversations/{missing}/usage", 404)
    cmp.call("未知会话消息分页", "GET", f"/api/conversations/{missing}/messages", 200)


def compare_memories(cmp, tag):
    payload = {"content": f"  测试偏好  {tag}  ", "kind": "preference"}
    results = [side.request("POST", "/api/memories", payload) for side in cmp.backends]
    paths = []
    for side, result in zip(cmp.backends, results, strict=True):
        assert result.status == 201, result
        paths.append(
            "/api/memories/" + side.track("memories", result.field("id"), "memory")
        )
    cmp.responses("新增记忆", results, 201)
    results = cmp.each("PATCH", paths, {"is_pinned": True, "kind": "context"})
    cmp.responses("修改记忆", results, 200)
    lists = [side.request("GET", "/api/memories") for side in cmp.backends]
    for side, result in zip(cmp.backends, lists, strict=True):
        assert result.status == 200, result
        result.body = [item for item in result.body if item["id"] in side.ids]
        assert len(result.body) == 1
    cmp.responses("记忆列表", lists, 200)
    cmp.responses("删除记忆", cmp.each("DELETE", paths), 204)
    cmp.responses("重复删除记忆", cmp.each("DELETE", paths), 404)


def compare_documents(cmp, tag):
    name = f"{tag}.md"
    content = f"# 采购流程\n\n采购验收流程包含核验订单、签收确认和发票归档。\n\n{tag} 是这篇文档用于对照的关键字。\n".encode()
    request, headers = multipart(tag, name, content, "text/markdown")
    paths = upload(cmp, request, headers, "上传 Markdown")
    compare_ingested(cmp, paths)
    for side, path in zip(cmp.backends, paths, strict=True):
        result = side.request("GET", path + "/file")
        assert result.body == content, result
    files = cmp.each("GET", [path + "/file" for path in paths])
    for result in files:
        value = result.headers["content-type"]
        result.headers["content-type"] = re.sub(r";\s*", ";", value.lower())
    cmp.responses(
        "下载原文件",
        files,
        200,
        ("content-disposition", "content-type", "x-content-type-options"),
    )
    ranges = cmp.each(
        "GET", [path + "/file" for path in paths], headers={"Range": "bytes=0-9"}
    )
    cmp.responses("原文件 Range", ranges, 206, ("content-range",))
    assert all(result.body == content[:10] for result in ranges)
    docs = [side.request("GET", "/api/documents") for side in cmp.backends]
    for side, result in zip(cmp.backends, docs, strict=True):
        assert result.status == 200, result
        result.body = [
            item for item in result.body if side.ids.get(item["id"]) == "document"
        ]
        assert len(result.body) == 1
    cmp.responses("文档列表", docs, 200)
    duplicates = cmp.each("POST", ["/api/documents"] * 2, request, headers)
    assert all(item.field("duplicate") is True for item in duplicates)
    cmp.responses("文档去重", duplicates, 202)
    compare_search(cmp, tag)
    compare_search(cmp, "采购验收流程", "中文关键词检索")
    reruns = [
        poll(
            lambda side=side, path=path: side.request("POST", path + "/reprocess"),
            lambda response: response.field("document")["status"] == "pending",
            "等待上一个入库任务退出",
        )
        for side, path in zip(cmp.backends, paths, strict=True)
    ]
    cmp.responses("文档重跑", reruns, 202)
    compare_ingested(cmp, paths)
    compare_search(cmp, tag)
    cmp.responses("删除文档", cmp.each("DELETE", paths), 204)
    cmp.responses("重复删除文档", cmp.each("DELETE", paths), 404)


def multipart(tag, name, content, mime):
    boundary = tag + "-boundary"
    request = (
        (
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\n'
            f"Content-Type: {mime}\r\n\r\n"
        ).encode()
        + content
        + f"\r\n--{boundary}--\r\n".encode()
    )
    return request, {"content-type": "multipart/form-data; boundary=" + boundary}


def upload(cmp, request, headers, label):
    results = []
    paths = []
    for side in cmp.backends:
        result = side.request("POST", "/api/documents", request, headers)
        assert result.status == 202 and result.field("duplicate") is False, result
        document = result.field("document")
        paths.append(
            "/api/documents/" + side.track("documents", document["id"], "document")
        )
        results.append(result)
    cmp.responses(label, results, 202)
    return paths


def compare_fixture(cmp, tag, fixture):
    request, headers = multipart(
        tag, tag + fixture.suffix, fixture.read_bytes(), "application/octet-stream"
    )
    paths = upload(cmp, request, headers, f"上传样本 {fixture.name}")
    compare_ingested(cmp, paths)
    cmp.responses(f"清理样本 {fixture.name}", cmp.each("DELETE", paths), 204)


def compare_ingested(cmp, paths):
    results = [
        poll(
            lambda side=side, path=path: side.request("GET", path),
            lambda result: result.field("status") in {"ready", "failed"},
            "等待解析",
        )
        for side, path in zip(cmp.backends, paths, strict=True)
    ]
    assert all(result.field("status") == "ready" for result in results), results
    cmp.responses("文档解析状态", results, 200)
    for suffix, label in [
        ("/content", "文档正文"),
        ("/chunks?limit=1&offset=0", "分页查看切片"),
    ]:
        cmp.responses(label, cmp.each("GET", [path + suffix for path in paths]), 200)


def compare_search(cmp, query, label="关键词与向量检索"):
    results = [
        poll(
            lambda side=side: side.request(
                "GET", "/api/search?" + urlencode({"q": query, "limit": 1})
            ),
            lambda result, side=side: any(
                side.ids.get(hit["doc_id"]) == "document"
                for hit in result.field("hits")
            ),
            "等待索引",
        )
        for side in cmp.backends
    ]
    for result in results:
        for hit in result.field("hits"):
            assert type(hit["chunk_id"]) is int and hit["chunk_id"] > 0
            hit["chunk_id"] = "<切片主键>"
    cmp.responses(label, results, 200)
