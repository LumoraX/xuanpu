"""有状态的假 Google 服务：内存里按访问令牌分主人，照官方 REST 的字段名回放。

只实现插件用到的端点的最小行为：日历、Tasks、通讯录、Gmail、云端硬盘、OAuth 与 userinfo。
``handler`` 直接交给 ``httpx.MockTransport``。
"""

from __future__ import annotations

import base64
import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qs

import httpx

Json = dict[str, Any]
_WRITE_METHODS = frozenset({"POST", "PATCH", "PUT", "DELETE"})
_FULLTEXT = re.compile(r"fullText contains '((?:[^'\\]|\\.)*)'")


@dataclass
class _Mailbox:
    """一位主人在 Google 那边的全部数据。"""

    events: dict[str, Json] = field(default_factory=dict)
    tasks: dict[str, Json] = field(default_factory=dict)
    people: dict[str, Json] = field(default_factory=dict)
    messages: dict[str, Json] = field(default_factory=dict)
    files: dict[str, Json] = field(default_factory=dict)


def _parse_dt(value: str) -> datetime:
    """解析带偏移的 RFC3339 时间。"""
    return datetime.fromisoformat(value)


def _event_bounds(item: Json) -> tuple[datetime, datetime]:
    """日程的起止；全天日程按当天 00:00 UTC。"""
    out: list[datetime] = []
    for key in ("start", "end"):
        part = item[key]
        if "date" in part:
            out.append(datetime.fromisoformat(part["date"]).replace(tzinfo=UTC))
        else:
            out.append(_parse_dt(part["dateTime"]))
    return out[0], out[1]


class FakeGoogle:
    """假 Google：``tokens`` 是令牌到主人邮箱，数据按邮箱分开。"""

    def __init__(self, tokens: dict[str, str] | None = None) -> None:
        """``tokens`` 缺省是 A、B 两位主人各一枚令牌。"""
        self.tokens: dict[str, str] = dict(tokens if tokens is not None else {
            "token-a": "a@x.com", "token-b": "b@x.com"})
        self.boxes: dict[str, _Mailbox] = {}
        self.calls: list[tuple[str, str]] = []
        self.requests: list[httpx.Request] = []
        self.forms: list[Json] = []
        self.expired: set[str] = set()
        self.refresh_result: Json | None = None
        self.token_owner = "a@x.com"
        self.page_size: int | None = None
        self._failures: list[tuple[str, str, int | Exception]] = []
        self._seq = 0

    # ---- 测试用的口子 ----

    def expire(self, token: str) -> None:
        """之后这枚令牌一律回 401。"""
        self.expired.add(token)

    def fail_once(self, method: str, path_part: str, outcome: int | Exception) -> None:
        """下一次方法与路径片段都对上的请求：``int`` 回该状态码，异常则抛出（请求仍记入 calls）。"""
        self._failures.append((method, path_part, outcome))

    def _paginate(self, items: list[Json], params: Any, key: str) -> Json:
        """按 ``pageToken``（偏移）切页；``page_size`` 可把页压小。空时不带 key（同官方）。"""
        size = int(params.get("maxResults") or params.get("pageSize") or len(items) or 1)
        if self.page_size is not None:
            size = min(size, self.page_size)
        start = int(params.get("pageToken", "0"))
        chunk = items[start:start + size]
        body: Json = {key: chunk} if chunk else {}
        if start + size < len(items):
            body["nextPageToken"] = str(start + size)
        return body

    def writes(self) -> list[tuple[str, str]]:
        """到日历与 Tasks 的写请求（方法，路径）。"""
        return [(m, p) for m, p in self.calls
                if m in _WRITE_METHODS and (p.startswith("/calendar/") or p.startswith("/tasks/"))]

    def box(self, owner: str) -> _Mailbox:
        """某位主人的数据（没有就建）。"""
        return self.boxes.setdefault(owner.lower(), _Mailbox())

    def _next(self, prefix: str) -> str:
        """递增的 id。"""
        self._seq += 1
        return f"{prefix}{self._seq}"

    def put_event(self, owner: str, item: Json) -> Json:
        """直接放一条原始日程；补 id 与默认的 organizer。"""
        item = dict(item)
        item.setdefault("id", self._next("ev"))
        item.setdefault("organizer", {"email": owner, "self": True})
        item.setdefault("htmlLink", f"https://calendar.google.com/event?eid={item['id']}")
        self.box(owner).events[item["id"]] = item
        return item

    def put_task(self, owner: str, title: str, *, assigned: bool = False) -> Json:
        """直接放一条待办；``assigned`` 为真表示派给了别人（带 assignmentInfo）。"""
        item: Json = {"id": self._next("tk"), "title": title, "status": "needsAction",
                      "webViewLink": "https://tasks.google.com/x"}
        if assigned:
            item["assignmentInfo"] = {"surfaceType": "DOCUMENT"}
        self.box(owner).tasks[item["id"]] = item
        return item

    def put_person(self, owner: str, name: str, email: str) -> Json:
        """直接放一个联系人。"""
        rid = self._next("people/c")
        item: Json = {"resourceName": rid, "names": [{"displayName": name}],
                      "emailAddresses": [{"value": email}]}
        self.box(owner).people[rid] = item
        return item

    def put_message(self, owner: str, *, subject: str, body: str) -> str:
        """直接放一封邮件（多段：text/plain 与 text/html），返回 id。"""
        mid = self._next("msg")

        def enc(text: str) -> str:
            """base64url 编码，去掉填充（Gmail 就是这样）。"""
            return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")

        self.box(owner).messages[mid] = {
            "id": mid, "threadId": mid, "internalDate": "1796000000000",
            "payload": {
                "mimeType": "multipart/alternative",
                "headers": [{"name": "From", "value": "Wang <wang@x.com>"},
                            {"name": "Subject", "value": subject},
                            {"name": "Date", "value": "Mon, 30 Nov 2026 09:00:00 +0000"}],
                "parts": [
                    {"mimeType": "text/plain", "body": {"data": enc(body)}},
                    {"mimeType": "text/html", "body": {"data": enc(f"<p>{body}</p>")}},
                ]},
            "_text": body, "_subject": subject}
        return mid

    def put_file(self, owner: str, *, name: str, body: str) -> str:
        """直接放一个云端硬盘文件，返回 id。"""
        fid = self._next("file")
        self.box(owner).files[fid] = {
            "id": fid, "name": name, "_body": body, "modifiedTime": "2026-11-30T09:00:00.000Z",
            "owners": [{"displayName": "Me", "emailAddress": owner}],
            "webViewLink": f"https://docs.google.com/document/d/{fid}/edit"}
        return fid

    # ---- 请求处理 ----

    def handler(self, request: httpx.Request) -> httpx.Response:
        """分发请求；记录（方法，路径）。"""
        path = request.url.path
        self.calls.append((request.method, path))
        self.requests.append(request)
        host = request.url.host
        for i, (method, part, outcome) in enumerate(self._failures):
            if method == request.method and part in path:
                del self._failures[i]
                if isinstance(outcome, Exception):
                    raise outcome
                return httpx.Response(outcome, json={"error": {"code": outcome}})
        if host == "oauth2.googleapis.com":
            return self._oauth(request, path)
        owner = self._owner(request)
        if owner is None:
            return httpx.Response(401, json={"error": {"code": 401, "status": "UNAUTHENTICATED"}})
        box = self.box(owner)
        if host == "openidconnect.googleapis.com":
            return httpx.Response(200, json={"sub": "1", "email": owner})
        routes = {"www.googleapis.com": self._www, "tasks.googleapis.com": self._tasks,
                  "people.googleapis.com": self._people, "gmail.googleapis.com": self._gmail}
        fn = routes.get(host)
        if fn is None:
            return httpx.Response(404, json={"error": "unknown host"})
        return fn(request, path, box, owner)

    def _owner(self, request: httpx.Request) -> str | None:
        """从 Bearer 令牌认主人；未知或已过期返回 None。"""
        auth = request.headers.get("authorization", "")
        token = auth.removeprefix("Bearer ").strip()
        if token in self.expired or token not in self.tokens:
            return None
        return self.tokens[token]

    def _oauth(self, request: httpx.Request, path: str) -> httpx.Response:
        """换令牌、刷新、撤销。"""
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        self.forms.append({"path": path, **form})
        if path == "/revoke":
            return httpx.Response(200, json={})
        if self.refresh_result is not None:
            status = 400 if "error" in self.refresh_result else 200
            return httpx.Response(status, json=self.refresh_result)
        new = self._next("tok-new-")
        self.tokens[new] = self.token_owner
        body: Json = {"access_token": new, "expires_in": 3599, "token_type": "Bearer",
                      "scope": "openid email https://www.googleapis.com/auth/calendar.events"}
        if form.get("grant_type") == "authorization_code":
            body["refresh_token"] = "refresh-1"
        return httpx.Response(200, json=body)

    # ---- 日历与云端硬盘（www.googleapis.com）----

    def _www(self, request: httpx.Request, path: str, box: _Mailbox, owner: str) -> httpx.Response:
        """日历与云端硬盘。"""
        if path.startswith("/drive/v3/files"):
            return self._drive(request, path, box)
        prefix = "/calendar/v3/calendars/primary/events"
        if not path.startswith(prefix):
            return httpx.Response(404, json={})
        rest = path.removeprefix(prefix).strip("/")
        return self._events(request, rest, box, owner)

    def _events(self, request: httpx.Request, rest: str, box: _Mailbox,
                owner: str) -> httpx.Response:
        """日程的列、建、读、改、删。"""
        params = request.url.params
        if not rest:
            if request.method == "GET":
                lo, hi = _parse_dt(params["timeMin"]), _parse_dt(params["timeMax"])
                items = [e for e in box.events.values()
                         if e.get("status") != "cancelled" and _event_bounds(e)[0] < hi and _event_bounds(e)[1] > lo]
                items.sort(key=lambda e: _event_bounds(e)[0])
                return httpx.Response(200, json=self._paginate(items, params, "items") or
                                      {"items": []})
            body = json.loads(request.content)
            if body.get("id") in box.events:  # 自定义 id 已被占用（含已取消的）
                return httpx.Response(409, json={"error": {"code": 409}})
            for att in body.get("attendees", []):
                att["self"] = att["email"].lower() == owner
            return httpx.Response(200, json=self.put_event(owner, body))
        item = box.events.get(rest)
        if item is None:
            return httpx.Response(404, json={"error": {"code": 404}})
        if request.method == "PATCH":
            item.update(json.loads(request.content))
        elif request.method == "DELETE":
            item["status"] = "cancelled"  # 同官方：删掉的日程留着，状态是已取消
            return httpx.Response(204)
        return httpx.Response(200, json=item)

    def _drive(self, request: httpx.Request, path: str, box: _Mailbox) -> httpx.Response:
        """云端硬盘：按 fullText 子串搜、按 id 取。"""
        public = ("id", "name", "owners", "modifiedTime", "webViewLink")

        def view(f: Json) -> Json:
            """去掉测试用的私有字段。"""
            return {k: f[k] for k in public}

        rest = path.removeprefix("/drive/v3/files").strip("/")
        if rest:
            f = box.files.get(rest)
            if f is None:
                return httpx.Response(404, json={})
            return httpx.Response(200, json=view(f))
        match = _FULLTEXT.search(request.url.params.get("q", ""))
        needle = re.sub(r"\\(.)", r"\1", match.group(1)).lower() if match else ""
        files = [view(f) for f in box.files.values()
                 if needle in f["name"].lower() or needle in f["_body"].lower()]
        return httpx.Response(200, json=self._paginate(files, request.url.params, "files"))

    # ---- Tasks ----

    def _tasks(self, request: httpx.Request, path: str, box: _Mailbox,
               owner: str) -> httpx.Response:
        """待办的列、建、读、改、删。"""
        prefix = "/tasks/v1/lists/@default/tasks"
        if not path.startswith(prefix):
            return httpx.Response(404, json={})
        rest = path.removeprefix(prefix).strip("/")
        if not rest:
            if request.method == "GET":
                show = request.url.params.get("showCompleted", "true") == "true"
                items = [t for t in box.tasks.values() if show or t["status"] != "completed"]
                return httpx.Response(200, json=self._paginate(
                    items, request.url.params, "items"))
            body = json.loads(request.content)
            created = self.put_task(owner, body["title"])
            created.update({k: v for k, v in body.items() if k != "title"})
            return httpx.Response(200, json=created)
        item = box.tasks.get(rest)
        if item is None:
            return httpx.Response(404, json={})
        if request.method == "PATCH":
            item.update(json.loads(request.content))
        elif request.method == "DELETE":
            del box.tasks[rest]
            return httpx.Response(204)
        return httpx.Response(200, json=item)

    # ---- 通讯录 ----

    def _people(self, request: httpx.Request, path: str, box: _Mailbox,
                owner: str) -> httpx.Response:
        """通讯录：列、搜、按 resourceName 取。"""
        if path == "/v1/people/me/connections":
            people = list(box.people.values())
            return httpx.Response(200, json=self._paginate(
                people, request.url.params, "connections"))
        if path == "/v1/people:searchContacts":
            needle = request.url.params.get("query", "").lower()
            hits = [p for p in box.people.values()
                    if needle in json.dumps(p, ensure_ascii=False).lower()]
            return httpx.Response(200, json={"results": [{"person": p} for p in hits]}
                                  if hits else {})
        person = box.people.get(path.removeprefix("/v1/"))
        if person is None:
            return httpx.Response(404, json={})
        return httpx.Response(200, json=person)

    # ---- Gmail ----

    def _gmail(self, request: httpx.Request, path: str, box: _Mailbox,
               owner: str) -> httpx.Response:
        """Gmail：按 q 子串列 id，按 id 读全文。"""
        prefix = "/gmail/v1/users/me/messages"
        rest = path.removeprefix(prefix).strip("/")
        if rest:
            msg = box.messages.get(rest)
            if msg is None:
                return httpx.Response(404, json={})
            return httpx.Response(200, json={k: v for k, v in msg.items()
                                             if not k.startswith("_")})
        needle = request.url.params.get("q", "").lower()
        ids = [{"id": m["id"], "threadId": m["threadId"]} for m in box.messages.values()
               if needle in m["_subject"].lower() or needle in m["_text"].lower()]
        return httpx.Response(200, json=self._paginate(ids, request.url.params, "messages"))
