"""对两个运行中的后端执行同一组接口场景，只清理本次创建的记录。"""

import argparse
import sys
import uuid
from contextlib import ExitStack
from pathlib import Path
from urllib.parse import urlencode

from compare_resources import (
    compare_documents,
    compare_fixture,
    compare_memories,
    compare_validation,
)
from compare_transport import Backend, Comparison, poll


def register_chat(cmp, payload, label):
    streams = []
    ids = []
    for side in cmp.backends:
        events = side.chat(payload)
        streams.append(events)
        assert events[0][0] == "session", events
        ids.append(side.track("conversations", events[0][1]["conversation_id"], label))
        side.remember_messages(events, label + "-question")
    return ids, streams


def compare_chat(cmp, tag):
    _, greeting = register_chat(cmp, {"message": "你好"}, "greeting")
    cmp.compare("寒暄 SSE", greeting)
    ids, streams = register_chat(cmp, {"message": f"{tag} 初始问题"}, "conversation")
    cmp.compare("提问 SSE", streams)
    paths = [f"/api/conversations/{entity}" for entity in ids]
    question_ids = [
        next(payload["message_id"] for event, payload in stream if event == "user")
        for stream in streams
    ]
    history(cmp, paths, "对话历史")
    cmp.responses("会话用量", cmp.each("GET", [path + "/usage" for path in paths]), 200)
    cmp.responses("会话改名", cmp.each("PATCH", paths, {"title": f"对照 {tag}"}), 200)
    query = "/api/conversations?" + urlencode({"q": tag, "scope": "title"})
    lists = [
        poll(
            lambda side=side: side.request("GET", query),
            lambda result, entity=entity: (
                result.status == 200
                and any(item["id"] == entity for item in result.body)
            ),
            "等待会话搜索",
        )
        for side, entity in zip(cmp.backends, ids, strict=True)
    ]
    cmp.responses("会话标题搜索", lists, 200)
    regenerate(cmp, ids)
    history(cmp, paths, "重新生成保留原提问")
    edited = [
        side.chat(
            {
                "message": f"{tag} 修改后的问题",
                "conversation_id": entity,
                "edit_message_id": question,
            }
        )
        for side, entity, question in zip(cmp.backends, ids, question_ids, strict=True)
    ]
    for side, stream in zip(cmp.backends, edited, strict=True):
        side.remember_messages(stream, "edited-question")
    cmp.compare("编辑重发 SSE", edited)
    history(cmp, paths, "编辑重发替换末轮")
    compare_body_search(cmp, ids, tag)
    cmp.responses("删除会话", cmp.each("DELETE", paths), 204)


def compare_body_search(cmp, ids, tag):
    streams = [
        side.chat({"message": f"{tag}body 只在后续消息提及", "conversation_id": entity})
        for side, entity in zip(cmp.backends, ids, strict=True)
    ]
    for side, stream in zip(cmp.backends, streams, strict=True):
        side.remember_messages(stream, "body-question")
    cmp.compare("后续提问 SSE", streams)
    query = "/api/conversations?" + urlencode(
        {"q": f"{tag}body", "scope": "title_and_content"}
    )
    lists = [
        poll(
            lambda side=side: side.request("GET", query),
            lambda result, entity=entity: (
                result.status == 200
                and any(
                    item["id"] == entity and item.get("snippet") for item in result.body
                )
            ),
            "等待会话正文搜索",
        )
        for side, entity in zip(cmp.backends, ids, strict=True)
    ]
    cmp.responses("会话正文搜索与高亮", lists, 200)


def regenerate(cmp, ids):
    streams = [
        side.chat(
            {
                "message": "重新生成这条回答",
                "conversation_id": entity,
                "regenerate": True,
            }
        )
        for side, entity in zip(cmp.backends, ids, strict=True)
    ]
    assert all(event != "user" for stream in streams for event, _ in stream)
    cmp.compare("重新生成 SSE", streams)


def history(cmp, paths, label):
    results = cmp.each("GET", [path + "/messages?limit=2" for path in paths])
    cursors = []
    for side, issue in zip(cmp.backends, results, strict=True):
        messages = issue.field("messages")
        assert [item["role"] for item in messages] == [
            "user",
            "assistant",
        ] and issue.field("has_more"), issue
        side.message_ids[messages[-1]["id"]] = label + "-answer"
        cursors.append(messages[0]["id"])
    cmp.responses(label, results, 200)
    previous = cmp.each(
        "GET",
        [
            path + f"/messages?before={cursor}"
            for path, cursor in zip(paths, cursors, strict=True)
        ],
    )
    assert all(item.field("messages") == [] for item in previous)
    cmp.responses("消息游标分页", previous, 200)


def compare_stop_resume(cmp, tag):
    paths = []
    ids = []
    for side in cmp.backends:
        events = side.chat(
            {"message": tag + " 用于测试停止续写的内容。" * 90}, stop=True
        )
        assert events[-1][0] == "token", events
        entity = side.track(
            "conversations", events[0][1]["conversation_id"], "partial-conversation"
        )
        ids.append(entity)
        paths.append(f"/api/conversations/{entity}/messages")
    partial = [
        poll(
            lambda side=side, path=path: side.request("GET", path),
            lambda response: any(row["stopped"] for row in response.field("messages")),
            "等待已停止消息",
        )
        for side, path in zip(cmp.backends, paths, strict=True)
    ]
    target = [result.field("messages")[-1]["id"] for result in partial]
    streams = [
        side.chat({"conversation_id": entity, "continue_message_id": message})
        for side, entity, message in zip(cmp.backends, ids, target, strict=True)
    ]
    prior = [result.field("messages")[-1]["content"] for result in partial]
    suffixes = []
    for before, stream, message in zip(prior, streams, target, strict=True):
        event, done = stream[-1]
        assert (
            event == "done"
            and done["message_id"] == message
            and done["content"].startswith(before)
        ), stream
        suffixes.append(done["content"][len(before) :])
    cmp.compare("停止后续写内容", suffixes)
    for response in cmp.each("GET", paths):
        assert [row["stopped"] for row in response.field("messages")] == [
            False,
            False,
        ], response
    errors = [
        side.chat({"conversation_id": entity, "continue_message_id": message})
        for side, entity, message in zip(cmp.backends, ids, target, strict=True)
    ]
    cmp.compare("拒绝二次续写", errors)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--python", default="http://127.0.0.1:8000")
    parser.add_argument("--spring", default="http://127.0.0.1:8080")
    parser.add_argument(
        "--fixture",
        action="append",
        type=Path,
        default=[],
        help="追加需要逐项对齐的真实文档样本",
    )
    parser.add_argument(
        "--stop-resume", action="store_true", help="追加断流、持久化和续写检查"
    )
    args = parser.parse_args()
    if args.python.rstrip("/") == args.spring.rstrip("/"):
        parser.error("请提供两个不同的后端地址")
    tag = "kbparity" + uuid.uuid4().hex[:10]
    backends = (Backend(args.python), Backend(args.spring))
    with ExitStack() as stack:
        for side in backends:
            stack.enter_context(side.cleanup)
            health = side.request("GET", "/api/health")
            assert health.status == 200 and health.field("ok"), health
            for provider in ("embedding_provider", "rerank_provider", "llm_provider"):
                assert health.field(provider) == "stub", (
                    f"{side.url} 的 {provider} 需要配置为 stub"
                )
        cmp = Comparison(*backends)
        compare_validation(cmp)
        compare_documents(cmp, tag)
        for fixture in args.fixture:
            compare_fixture(cmp, tag, fixture)
        compare_memories(cmp, tag)
        compare_chat(cmp, tag)
        if args.stop_resume:
            compare_stop_resume(cmp, tag)
        print(f"通过 {cmp.count} 组 HTTP / SSE 对照")


if __name__ == "__main__":
    try:
        main()
    except (AssertionError, OSError, KeyError) as error:
        print(error, file=sys.stderr)
        sys.exit(1)
