"""有状态的假飞书服务：内存里按用户访问令牌分主人，照官方 REST 的字段名回放。

只实现插件用到的端点的最小行为：OAuth、user_info、日历、任务 v2、通讯录、邮箱、云文档、消息、
应用令牌与发消息。所有业务响应都是 ``{"code": 0, "msg": "success", "data": ...}``；
``handler`` 直接交给 ``httpx.MockTransport``。
"""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx

Json = dict[str, Any]
_WRITE_METHODS = frozenset({"POST", "PATCH", "PUT", "DELETE"})
_API = "/open-apis"
_NOT_FOUND = {"code": 1254043, "msg": "not found"}


def ok(data: Json | None = None) -> httpx.Response:
    """成功响应：HTTP 200，``code=0``。"""
    return httpx.Response(200, json={"code": 0, "msg": "success", "data": data or {}})


def missing() -> httpx.Response:
    """找不到：HTTP 404，带非零 ``code``。"""
    return httpx.Response(404, json=_NOT_FOUND)


@dataclass
class _Box:
    """一位主人在飞书那边的全部数据。"""

    events: dict[str, Json] = field(default_factory=dict)
    tasks: dict[str, Json] = field(default_factory=dict)
    people: dict[str, Json] = field(default_factory=dict)
    mails: dict[str, Json] = field(default_factory=dict)
    docs: dict[str, Json] = field(default_factory=dict)
    chats: dict[str, str] = field(default_factory=dict)
    messages: dict[str, Json] = field(default_factory=dict)
    event_keys: dict[str, str] = field(default_factory=dict)
    task_tokens: dict[str, str] = field(default_factory=dict)


def _bounds(item: Json) -> tuple[datetime, datetime]:
    """日程的起止；全天日程按当天 00:00 UTC。"""
    out: list[datetime] = []
    for key in ("start_time", "end_time"):
        part = item[key]
        if "date" in part:
            out.append(datetime.fromisoformat(part["date"]).replace(tzinfo=UTC))
        else:
            out.append(datetime.fromtimestamp(int(part["timestamp"]), UTC))
    return out[0], out[1]


class FakeFeishu:
    """假飞书：``tokens`` 是用户令牌到 open_id，数据按 open_id 分开。"""

    def __init__(self, tokens: dict[str, str] | None = None) -> None:
        """``tokens`` 缺省是 A、B 两位主人各一枚令牌。"""
        self.tokens: dict[str, str] = dict(tokens if tokens is not None else {
            "token-a": "ou_a", "token-b": "ou_b"})
        self.profiles: dict[str, Json] = {
            "ou_a": {"open_id": "ou_a", "name": "甲", "email": "A@x.com"},
            "ou_b": {"open_id": "ou_b", "name": "乙", "email": "b@x.com"}}
        self.boxes: dict[str, _Box] = {}
        self.calls: list[tuple[str, str]] = []
        self.requests: list[httpx.Request] = []
        self.forms: list[Json] = []
        self.expired: set[str] = set()
        self.refresh_result: Json | None = None
        self.token_owner = "ou_a"
        self.page_size: int | None = None
        self.messages_sent: list[tuple[str, str]] = []
        self.tenant_tokens: set[str] = set()
        self.app = ("app-id", "app-secret")
        self._refresh_valid: set[str] = {"refresh-1"}
        self._failures: list[tuple[str, str, int | Exception | Json]] = []
        self._seq = 0

    # ---- 测试用的口子 ----

    def expire(self, token: str) -> None:
        """之后这枚令牌一律回 HTTP 200 + ``code=99991677``（令牌过期）。"""
        self.expired.add(token)

    def fail_once(self, method: str, path_part: str, outcome: int | Exception | Json) -> None:
        """下一次方法与路径片段都对上的请求：``int`` 回该状态码，异常则抛出，``dict`` 原样当
        HTTP 200 的响应体（如 ``{"code": 1254000}``）；请求仍记入 calls。"""
        self._failures.append((method, path_part, outcome))

    def writes(self) -> list[tuple[str, str]]:
        """到日历与任务的写请求（方法，路径）；取主日历虽是 POST 但只读，不算。"""
        return [(m, p) for m, p in self.calls if m in _WRITE_METHODS
                and (f"{_API}/calendar/" in p or f"{_API}/task/" in p)
                and not p.endswith("/calendars/primary")]

    def box(self, owner: str) -> _Box:
        """某位主人的数据（没有就建）。"""
        return self.boxes.setdefault(owner, _Box())

    def _next(self, prefix: str) -> str:
        """递增的 id。"""
        self._seq += 1
        return f"{prefix}{self._seq}"

    def calendar_id(self, owner: str) -> str:
        """主人的主日历 id。"""
        return f"cal_{owner}"

    def put_event(self, owner: str, *, title: str, start: datetime, end: datetime,
                  attendees: tuple[str, ...] = (), organizer_mine: bool = True,
                  all_day: bool = False) -> Json:
        """直接放一条日程；``attendees`` 是 open_id（或邮箱，当外部参与人）。"""
        eid = self._next("ev")
        if all_day:
            times: Json = {"start_time": {"date": start.date().isoformat()},
                           "end_time": {"date": end.date().isoformat()}}
        else:
            times = {"start_time": {"timestamp": str(int(start.timestamp())),
                                    "timezone": "UTC"},
                     "end_time": {"timestamp": str(int(end.timestamp())), "timezone": "UTC"}}
        item: Json = {
            "event_id": eid, "summary": title, "status": "confirmed",
            "free_busy_status": "busy", "app_link": f"https://applink.feishu.cn/ev/{eid}",
            "organizer_calendar_id": (self.calendar_id(owner) if organizer_mine
                                      else "cal_someone_else"),
            "_attendees": [
                {"type": "user", "user_id": a, "attendee_id": f"at_{a}"} if a.startswith("ou_")
                else {"type": "third_party", "third_party_email": a, "attendee_id": f"at_{a}"}
                for a in attendees], **times}
        self.box(owner).events[eid] = item
        return item

    def put_task(self, owner: str, title: str, *, assigned_to_others: bool = False) -> Json:
        """直接放一条任务；``assigned_to_others`` 为真表示还有别的成员。"""
        guid = self._next("tk")
        members = [{"id": owner, "type": "user", "role": "assignee"}]
        if assigned_to_others:
            members.append({"id": "ou_other", "type": "user", "role": "assignee"})
        item: Json = {"guid": guid, "summary": title, "completed_at": "0", "members": members,
                      "url": f"https://applink.feishu.cn/client/todo/detail?guid={guid}"}
        self.box(owner).tasks[guid] = item
        return item

    def put_person(self, owner: str, name: str, email: str) -> Json:
        """直接放一个联系人。"""
        oid = self._next("ou_c")
        item: Json = {"open_id": oid, "name": name, "email": email}
        self.box(owner).people[oid] = item
        return item

    def put_mail(self, owner: str, *, subject: str, body: str) -> str:
        """直接放一封邮件，返回 id。"""
        mid = self._next("mail")
        enc = base64.urlsafe_b64encode(body.encode()).decode().rstrip("=")
        self.box(owner).mails[mid] = {
            "message_id": mid, "subject": subject, "internal_date": "1796000000000",
            "head_from": {"name": "Wang", "mail_address": "wang@x.com"},
            "body_plain_text": enc, "_text": body}
        return mid

    def put_doc(self, owner: str, *, title: str, body: str) -> str:
        """直接放一篇云文档，返回 ``类型:token``。"""
        token = self._next("dox")
        self.box(owner).docs[token] = {
            "docs_token": token, "docs_type": "docx", "title": title, "owner_id": owner,
            "latest_modify_time": "1796000000", "url": f"https://x.feishu.cn/docx/{token}",
            "_body": body}
        return f"docx:{token}"

    def put_message(self, owner: str, *, text: str, at: datetime, chat: str = "oc_1",
                    msg_type: str = "text") -> str:
        """直接放一条消息（默认在会话 ``oc_1``「项目群」），返回 id。"""
        box = self.box(owner)
        box.chats.setdefault(chat, "项目群" if chat == "oc_1" else chat)
        mid = self._next("om")
        content = json.dumps({"text": text}) if msg_type == "text" else "{}"
        box.messages[mid] = {
            "message_id": mid, "chat_id": chat, "msg_type": msg_type,
            "create_time": str(int(at.timestamp() * 1000)),
            "sender": {"id": "ou_wang", "id_type": "open_id", "sender_type": "user"},
            "body": {"content": content}}
        return mid

    def _paginate(self, items: list[Json], params: Any) -> Json:
        """按 ``page_token``（偏移）切页，带 ``has_more``；``page_size`` 属性可把页压小。"""
        size = int(params.get("page_size") or len(items) or 1)
        if self.page_size is not None:
            size = min(size, self.page_size)
        start = int(params.get("page_token", "0"))
        body: Json = {"items": items[start:start + size], "has_more": start + size < len(items)}
        if body["has_more"]:
            body["page_token"] = str(start + size)
        return body

    # ---- 请求处理 ----

    def handler(self, request: httpx.Request) -> httpx.Response:
        """分发请求；记录（方法，路径）。"""
        path = request.url.path
        self.calls.append((request.method, path))
        self.requests.append(request)
        for i, (method, part, outcome) in enumerate(self._failures):
            if method == request.method and part in path:
                del self._failures[i]
                if isinstance(outcome, Exception):
                    raise outcome
                if isinstance(outcome, dict):
                    return httpx.Response(200, json=outcome)
                return httpx.Response(outcome, json={"code": outcome, "msg": "boom"})
        rest = path.removeprefix(_API)
        if rest == "/authen/v2/oauth/token":
            return self._oauth(request)
        if rest == "/auth/v3/tenant_access_token/internal":
            return self._tenant(request)
        if rest == "/im/v1/messages" and request.method == "POST":
            return self._send(request)
        auth = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
        if auth in self.expired:
            return httpx.Response(200, json={"code": 99991677, "msg": "token expired"})
        owner = self.tokens.get(auth)
        if owner is None:
            return httpx.Response(200, json={"code": 99991663, "msg": "token invalid"})
        return self._user_route(request, rest, owner)

    def _user_route(self, request: httpx.Request, rest: str, owner: str) -> httpx.Response:
        """用户令牌的业务端点分发。"""
        box = self.box(owner)
        if rest == "/authen/v1/user_info":
            return ok(self.profiles.get(owner, {"open_id": owner}))
        for prefix, fn in (("/calendar/v4/calendars/", self._calendar),
                           ("/task/v2/tasks", self._tasks),
                           ("/contact/v3/users", self._contacts),
                           ("/search/v1/user", self._contacts),
                           ("/mail/v1/user_mailboxes/me/messages", self._mail),
                           ("/suite/docs-api/search/object", self._docs),
                           ("/drive/v1/metas/batch_query", self._docs),
                           ("/im/v1/", self._im)):
            if rest.startswith(prefix):
                return fn(request, rest, box, owner)
        return httpx.Response(404, json={"code": 404, "msg": "unknown"})

    def _oauth(self, request: httpx.Request) -> httpx.Response:
        """换令牌与刷新（JSON）；刷新令牌每用一次作废、给新的。"""
        form = json.loads(request.content)
        self.forms.append(form)
        if self.refresh_result is not None:
            status = 400 if "error" in self.refresh_result else 200
            return httpx.Response(status, json=self.refresh_result)
        grant = form.get("grant_type")
        if grant == "refresh_token":
            if form.get("refresh_token") not in self._refresh_valid:
                return httpx.Response(400, json={"code": 20073, "error": "invalid_grant"})
            self._refresh_valid.discard(form["refresh_token"])
        new = self._next("tok-new-")
        self.tokens[new] = self.token_owner
        refresh = self._next("refresh-r")
        self._refresh_valid.add(refresh)
        body: Json = {"code": 0, "access_token": new, "expires_in": 7200, "token_type": "Bearer",
                      "scope": "offline_access calendar:calendar", "refresh_token": refresh,
                      "refresh_token_expires_in": 2592000}
        if grant == "authorization_code":
            self._refresh_valid.discard(refresh)
            body["refresh_token"] = "refresh-1"
            self._refresh_valid.add("refresh-1")
        return httpx.Response(200, json=body)

    def _tenant(self, request: httpx.Request) -> httpx.Response:
        """应用令牌：app_id 与 secret 对才发。"""
        form = json.loads(request.content)
        if (form.get("app_id"), form.get("app_secret")) != self.app:
            return httpx.Response(200, json={"code": 10003, "msg": "invalid param"})
        token = self._next("tenant-token-")
        self.tenant_tokens.add(token)
        return httpx.Response(200, json={"code": 0, "msg": "ok", "tenant_access_token": token,
                                         "expire": 7200})

    def _send(self, request: httpx.Request) -> httpx.Response:
        """发消息（只认应用令牌）；记收件人与文本。"""
        token = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
        if token not in self.tenant_tokens:
            return httpx.Response(200, json={"code": 99991663, "msg": "token invalid"})
        body = json.loads(request.content)
        assert request.url.params["receive_id_type"] == "open_id"
        self.messages_sent.append((body["receive_id"], json.loads(body["content"])["text"]))
        return ok({"message_id": self._next("om_sent")})

    # ---- 日历 ----

    def _calendar(self, request: httpx.Request, rest: str, box: _Box,
                  owner: str) -> httpx.Response:
        """主日历、日程的列、建、读、改、删与参与人。"""
        parts = rest.removeprefix("/calendar/v4/calendars/").split("/")
        if parts == ["primary"]:
            return ok({"calendars": [{"calendar": {"calendar_id": self.calendar_id(owner)},
                                      "user_id": owner}]})
        if parts[0] != self.calendar_id(owner) or parts[1:2] != ["events"]:
            return missing()
        params = request.url.params
        if len(parts) == 2:
            if request.method == "GET":
                lo = datetime.fromtimestamp(int(params["start_time"]), UTC)
                hi = datetime.fromtimestamp(int(params["end_time"]), UTC)
                items = [self._public(e) for e in box.events.values()
                         if _bounds(e)[0] < hi and _bounds(e)[1] > lo]
                items.sort(key=lambda e: _bounds(e)[0])
                return ok(self._paginate(items, params))
            body = json.loads(request.content)
            key = params.get("idempotency_key")
            if key and key in box.event_keys and box.event_keys[key] in box.events:
                return ok({"event": self._public(box.events[box.event_keys[key]])})
            item = self.put_event(owner, title=body.get("summary", ""),
                                  start=datetime.now(UTC), end=datetime.now(UTC))
            item.update({k: v for k, v in body.items() if k != "attendees"})
            if key:
                box.event_keys[key] = item["event_id"]
            return ok({"event": self._public(item)})
        item = box.events.get(parts[2])
        if item is None:
            return missing()
        if len(parts) == 4 and parts[3] == "attendees":
            return ok(self._paginate(item["_attendees"], params))
        if request.method == "PATCH":
            item.update(json.loads(request.content))
        elif request.method == "DELETE":
            del box.events[parts[2]]
            return ok()
        return ok({"event": self._public(item)})

    @staticmethod
    def _public(item: Json) -> Json:
        """去掉测试用的私有字段。"""
        return {k: v for k, v in item.items() if not k.startswith("_")}

    # ---- 任务 ----

    def _tasks(self, request: httpx.Request, rest: str, box: _Box,
               owner: str) -> httpx.Response:
        """任务的列、建、读、改、删。"""
        guid = rest.removeprefix("/task/v2/tasks").strip("/")
        if not guid:
            if request.method == "GET":
                params = request.url.params
                items = [t for t in box.tasks.values()
                         if params.get("completed") != "false" or t["completed_at"] == "0"]
                return ok(self._paginate(items, params))
            body = json.loads(request.content)
            token = body.get("client_token")
            if token and token in box.task_tokens and box.task_tokens[token] in box.tasks:
                return ok({"task": box.tasks[box.task_tokens[token]]})
            created = self.put_task(owner, body["summary"])
            created.update({k: v for k, v in body.items()})
            if token:
                box.task_tokens[token] = created["guid"]
            return ok({"task": created})
        item = box.tasks.get(guid)
        if item is None:
            return missing()
        if request.method == "PATCH":
            body = json.loads(request.content)
            item.update({k: v for k, v in body["task"].items() if k in body["update_fields"]})
        elif request.method == "DELETE":
            del box.tasks[guid]
            return ok()
        return ok({"task": item})

    # ---- 通讯录 ----

    def _contacts(self, request: httpx.Request, rest: str, box: _Box,
                  owner: str) -> httpx.Response:
        """通讯录：搜、列根部门、按 open_id 取。"""
        params = request.url.params
        if rest == "/search/v1/user":
            needle = params.get("query", "").lower()
            hits = [{"open_id": p["open_id"], "name": p["name"]} for p in box.people.values()
                    if needle in json.dumps(p, ensure_ascii=False).lower()]
            page = self._paginate(hits, params)
            return ok({"users": page["items"], "has_more": page["has_more"],
                       **({"page_token": page["page_token"]} if "page_token" in page else {})})
        if rest == "/contact/v3/users/find_by_department":
            return ok(self._paginate(list(box.people.values()), params))
        person = box.people.get(rest.removeprefix("/contact/v3/users/"))
        return ok({"user": person}) if person else missing()

    # ---- 邮箱 ----

    def _mail(self, request: httpx.Request, rest: str, box: _Box,
              owner: str) -> httpx.Response:
        """邮箱：按 query 子串列 id，按 id 读全文。"""
        mid = rest.removeprefix("/mail/v1/user_mailboxes/me/messages").strip("/")
        if mid:
            msg = box.mails.get(mid)
            return ok({"message": self._public(msg)}) if msg else missing()
        needle = request.url.params.get("query", "").lower()
        ids = [m["message_id"] for m in box.mails.values()
               if needle in m["subject"].lower() or needle in m["_text"].lower()]
        return ok(self._paginate(ids, request.url.params))

    # ---- 云文档 ----

    def _docs(self, request: httpx.Request, rest: str, box: _Box,
              owner: str) -> httpx.Response:
        """云文档：按关键词搜（偏移翻页）、批量取元信息。"""
        body = json.loads(request.content)
        if rest == "/drive/v1/metas/batch_query":
            metas, failed = [], []
            for doc in body["request_docs"]:
                found = box.docs.get(doc["doc_token"])
                if found is None:
                    failed.append({"token": doc["doc_token"], "code": 970005})
                else:
                    metas.append({"doc_token": found["docs_token"],
                                  "doc_type": found["docs_type"], "title": found["title"],
                                  "owner_id": found["owner_id"], "url": found["url"],
                                  "latest_modify_time": found["latest_modify_time"]})
            return ok({"metas": metas, "failed_list": failed})
        needle = body["search_key"].lower()
        hits = [self._public(d) for d in box.docs.values()
                if needle in d["title"].lower() or needle in d["_body"].lower()]
        offset, count = body.get("offset", 0), body.get("count", 50)
        if self.page_size is not None:
            count = min(count, self.page_size)
        return ok({"docs_entities": hits[offset:offset + count],
                   "has_more": offset + count < len(hits), "total": len(hits)})

    # ---- 消息 ----

    def _im(self, request: httpx.Request, rest: str, box: _Box, owner: str) -> httpx.Response:
        """会话与消息：列会话、取会话、按会话列消息、按 id 取消息。"""
        params = request.url.params
        if rest == "/im/v1/chats":
            chats = [{"chat_id": c, "name": n} for c, n in box.chats.items()]
            return ok(self._paginate(chats, params))
        if rest.startswith("/im/v1/chats/"):
            cid = rest.removeprefix("/im/v1/chats/")
            return ok({"name": box.chats[cid]}) if cid in box.chats else missing()
        if rest == "/im/v1/messages":
            since = int(params.get("start_time", "0")) * 1000
            items = [m for m in box.messages.values()
                     if m["chat_id"] == params.get("container_id")
                     and int(m["create_time"]) >= since]
            items.sort(key=lambda m: int(m["create_time"]), reverse=True)
            return ok(self._paginate(items, params))
        msg = box.messages.get(rest.removeprefix("/im/v1/messages/"))
        return ok({"items": [msg]}) if msg else missing()
