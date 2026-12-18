"""对照请求、规范化及差异输出。"""

import json
import time
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import datetime
from urllib.error import HTTPError
from urllib.request import Request, urlopen

TIMESTAMPS = {"created_at", "updated_at", "last_used_at", "last_active_at"}
DURATION = {
    "total_ms",
    "intent_ms",
    "retrieval_ms",
    "memory_ms",
    "llm_ms",
    "duration_ms",
}


@dataclass
class Result:
    status: int
    headers: dict[str, str]
    body: object

    def field(self, key):
        assert isinstance(self.body, dict), self.body
        return self.body[key]


class Backend:
    def __init__(self, url):
        self.url = url.rstrip("/")
        self.ids = {}
        self.message_ids = {}
        self.cleanup = ExitStack()

    def open(self, method, path, body=None, headers=None):
        headers = dict(headers or {})
        if isinstance(body, dict):
            body = json.dumps(body, ensure_ascii=False).encode()
            headers["content-type"] = "application/json"
        try:
            return urlopen(
                Request(self.url + path, data=body, headers=headers, method=method),
                timeout=25,
            )
        except HTTPError as error:
            return error

    def request(self, method, path, body=None, headers=None):
        with self.open(method, path, body, headers) as response:
            content = response.read()
            headers = {key.lower(): value for key, value in response.headers.items()}
            if headers.get("content-type", "").startswith("application/json"):
                content = json.loads(content)
            return Result(response.status, headers, content)

    def track(self, group, entity_id, label):
        self.ids[entity_id] = label
        self.cleanup.callback(self.request, "DELETE", f"/api/{group}/{entity_id}")
        return entity_id

    def remember_messages(self, events, label):
        for event, payload in events:
            if event == "user":
                self.message_ids[payload["message_id"]] = label

    def chat(self, payload, *, stop=False):
        with self.open("POST", "/api/chat", payload) as response:
            status = response.status
            headers = {key.lower(): value for key, value in response.headers.items()}
            assert status == 200, (self.url, status, response.read())
            assert headers.get("cache-control") == "no-cache", headers
            assert headers.get("x-accel-buffering") == "no", headers
            assert headers.get("content-type", "").startswith("text/event-stream"), (
                headers
            )
            events = []
            pending = {}
            for raw in response:
                line = raw.decode().strip("\r\n")
                if line.startswith("event:"):
                    pending["event"] = line[6:].strip()
                if line.startswith("data:"):
                    pending["data"] = json.loads(line[5:])
                if line == "" and pending:
                    event = pending["event"]
                    events.append((event, pending["data"]))
                    pending = {}
                    if stop and event == "token":
                        break
            return events

    def normalize(self, value, field=""):
        if isinstance(value, dict):
            return {key: self.normalize(item, key) for key, item in value.items()}
        if isinstance(value, (tuple, list)):
            return [self.normalize(item, field) for item in value]
        if field in TIMESTAMPS and isinstance(value, str):
            date = datetime.fromisoformat(value)
            assert date.utcoffset() is not None, value
            return "<时间>"
        if field in DURATION and type(value) is int:
            assert value >= 0, (field, value)
            return "<耗时>"
        if isinstance(value, str):
            return self.ids.get(value, value)
        if type(value) is int and field in {"id", "message_id"}:
            return self.message_ids.get(value, value)
        if isinstance(value, float) and field in {"score", "similarity"}:
            return round(value, 5)
        return value


class Comparison:
    def __init__(self, left, right):
        self.backends = (left, right)
        self.count = 0

    def compare(self, label, values):
        normalized = [
            side.normalize(value)
            for side, value in zip(self.backends, values, strict=True)
        ]
        if normalized[0] != normalized[1]:
            path, left, right = difference(*normalized)
            raise AssertionError(
                f"{label} {path}\nPython {short(left)}\nSpring {short(right)}"
            )
        self.count += 1
        print(f"通过 {label}", flush=True)

    def responses(self, label, values, status, headers=()):
        for value in values:
            assert value.status == status, (
                f"{label} 预期 {status}，实际 {value.status} {value.body}"
            )
        self.compare(
            label,
            [
                (value.body, {key: value.headers[key] for key in headers})
                for value in values
            ],
        )

    def call(self, label, method, path, status, body=None, headers=()):
        results = [side.request(method, path, body) for side in self.backends]
        self.responses(label, results, status, headers)
        return results

    def each(self, method, paths, body=None, headers=None):
        return [
            side.request(method, path, body, headers)
            for side, path in zip(self.backends, paths, strict=True)
        ]


def difference(left, right, path="$"):
    if isinstance(left, dict) and isinstance(right, dict):
        for key in sorted(left.keys() | right.keys()):
            if key not in left or key not in right:
                return (
                    f"{path}.{key}",
                    left.get(key, "<字段缺失>"),
                    right.get(key, "<字段缺失>"),
                )
            if left[key] != right[key]:
                return difference(left[key], right[key], f"{path}.{key}")
    if isinstance(left, list) and isinstance(right, list):
        for index, (item, other) in enumerate(zip(left, right)):
            if item != other:
                return difference(item, other, f"{path}[{index}]")
        if len(left) != len(right):
            return f"{path}.length", len(left), len(right)
    return path, left, right


def short(value):
    return json.dumps(value, ensure_ascii=False, default=str)[:1200]


def poll(read, predicate, description, seconds=20):
    until = time.monotonic() + seconds
    while True:
        result = read()
        if predicate(result):
            return result
        if time.monotonic() >= until:
            raise AssertionError(f"{description}超时，最后响应 {result}")
        time.sleep(0.18)
