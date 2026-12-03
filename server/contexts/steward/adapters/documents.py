"""管家的文档与全文索引读写：对话消息、请求幂等、关注、跟进、魂、档案、晨报。

全部经 ``Storage``（文档、事务、全文索引）；每次读写都带调用方给的作用域，本模块不换执行者
（管家写消息与事件时，调用方传入管家执行者的作用域）。

集合与约定：

- ``steward.message``：一条消息一份文档，``n`` 是主人名下从 1 起连续的序号（顶层字段，供排序与翻页）；
  ``n`` 由 ``steward.counter/messages`` 在同一事务里带期望版本递增，冲突重试至多 5 次；
- ``steward.request``：文档 id 是 ``sha256(request_id)[:32]``，新建带 ``expected_version=None``，
  所以同一 ``request_id`` 并发认领只有一方成功；
- 关注、跟进、魂、档案、晨报各一个集合；晨报文档 id 是主人当地日期，同一天只成一份；
- ``steward.turn``：一轮管家的进度（按主人消息 id），只记已办成的引用（事项、文件、断言、
  约定、委托、派工的 id），同一条话重跑时据此跳过已办的，不放主人原话。

``RequestRecord`` / ``ConcernRecord`` 的 ``version`` 是文档版本：0 表示还没存过。全文索引在事务
提交之后更新（索引是派生数据，重建即可）。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Any, Literal

from server.contexts.steward.domain.followups import FollowUp
from server.contexts.steward.domain.messages import (
    Message,
    MessagePage,
    message_body,
    message_from_body,
)
from server.contexts.steward.domain.soul import ButlerProfile, Soul
from server.kernel.errors import NotFoundError
from server.kernel.scope import OWNER_LABEL
from server.kernel.storage.ports import Document, VersionConflict

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Mapping, Sequence

    from server.contexts.steward.domain.attention import ConcernKind
    from server.kernel.scope import Label, Scope
    from server.kernel.storage.ports import Storage, UnitOfWork

MESSAGES = "steward.message"
REQUESTS = "steward.request"
COUNTER = "steward.counter"
CONCERNS = "steward.concern"
FOLLOWUPS = "steward.followup"
SOULS = "steward.soul"
PROFILES = "steward.profile"
BRIEFS = "steward.brief"
TURNS = "steward.turn"
CONVERSATION_NS = "steward.conversation"

_COUNTER_ID = "messages"
_SINGLETON_ID = "current"
_RETRIES = 5
_PAGE = 200


@dataclass(frozen=True)
class PendingEvent:
    """随文档同一事务写下的事件。"""

    type: str
    payload: Mapping[str, Any]
    commission_id: str | None = None


@dataclass(frozen=True)
class RequestRecord:
    """一次对话请求的处理进度；``version`` 为 0 表示还没存过。"""

    request_id: str
    owner_message_id: str
    ack_message_id: str | None
    reply_message_id: str | None
    state: Literal["queued", "working", "done"]
    version: int


@dataclass(frozen=True)
class ConcernRecord:
    """一条关注；``version`` 为 0 表示还没存过。"""

    id: str
    kind: ConcernKind
    ref: str | None
    evidence_ref: str | None
    summary: str
    score: float
    surfaced: bool
    dismissed: bool
    last_surfaced_at: datetime | None
    version: int
    label: Label
    """摘要用到的数据的标签；改写（打发掉等）时原样带着，不换成主人的。"""


class _RequestTaken(Exception):  # noqa: N818 —— 内部信号，不是错误
    """认领时发现同一 request_id 已有记录（事务里抛出以回滚）。"""


def request_doc_id(request_id: str) -> str:
    """请求文档 id：``sha256(request_id)`` 的前 32 位。"""
    return hashlib.sha256(request_id.encode("utf-8")).hexdigest()[:32]


def _utc_iso(at: datetime | None) -> str | None:
    """换成 UTC 的 ISO 串（同一种写法才能按字典序比较）；None 原样返回。"""
    return None if at is None else at.astimezone(UTC).isoformat()


def _request_body(r: RequestRecord) -> dict[str, Any]:
    """请求记录的文档正文。"""
    return {"request_id": r.request_id, "owner_message_id": r.owner_message_id,
            "ack_message_id": r.ack_message_id, "reply_message_id": r.reply_message_id,
            "state": r.state}


def _request_of(doc: Document) -> RequestRecord:
    """文档还原成请求记录。"""
    b = doc.body
    return RequestRecord(b["request_id"], b["owner_message_id"], b["ack_message_id"],
                         b["reply_message_id"], b["state"], doc.version)


def _concern_body(c: ConcernRecord) -> dict[str, Any]:
    """关注的文档正文。"""
    return {"kind": c.kind, "ref": c.ref, "evidence_ref": c.evidence_ref,
            "summary": c.summary, "score": c.score, "surfaced": c.surfaced,
            "dismissed": c.dismissed, "last_surfaced_at": _utc_iso(c.last_surfaced_at)}


def _concern_of(doc: Document) -> ConcernRecord:
    """文档还原成关注。"""
    b = doc.body
    last = b["last_surfaced_at"]
    return ConcernRecord(doc.id, b["kind"], b["ref"], b["evidence_ref"], b["summary"],
                         b["score"], b["surfaced"], b["dismissed"],
                         None if last is None else datetime.fromisoformat(last), doc.version,
                         doc.label)


def _followup_body(f: FollowUp) -> dict[str, Any]:
    """跟进的文档正文（时间统一成 UTC，next_at 要能排序）。"""
    return {"kind": f.kind, "ref": f.ref, "reason": f.reason, "next_at": _utc_iso(f.next_at),
            "nudged_at": _utc_iso(f.nudged_at), "state": f.state}


def _followup_of(doc: Document) -> FollowUp:
    """文档还原成跟进。"""
    b = doc.body
    nudged = b["nudged_at"]
    return FollowUp(doc.id, b["kind"], b["ref"], b["reason"],
                    datetime.fromisoformat(b["next_at"]),
                    None if nudged is None else datetime.fromisoformat(nudged), b["state"],
                    doc.label)


def _profile_body(p: ButlerProfile) -> dict[str, Any]:
    """档案的文档正文。"""
    return {"name": p.name, "outward_mode": p.outward_mode,
            "outward_asked_at": _utc_iso(p.outward_asked_at),
            "onboarding_started_at": _utc_iso(p.onboarding_started_at),
            "onboarding_asked": list(p.onboarding_asked)}


def _profile_of(doc: Document) -> ButlerProfile:
    """文档还原成档案。"""
    b = doc.body

    def when(key: str) -> datetime | None:
        """可空时间字段。"""
        return None if b[key] is None else datetime.fromisoformat(b[key])

    return ButlerProfile(b["name"], b["outward_mode"], when("outward_asked_at"),
                         when("onboarding_started_at"), tuple(b["onboarding_asked"]),
                         doc.version)


def _append_events(uow: UnitOfWork, events: Sequence[PendingEvent], label: Label) -> None:
    """把待写事件登记进事务。"""
    for e in events:
        uow.events.append(e.type, e.payload, label=label, commission_id=e.commission_id)


class StewardDocuments:
    """管家的文档读写适配器；存储延迟取（组合时还没装好）。"""

    def __init__(self, storage: Callable[[], Storage], *,
                 clock: Callable[[], datetime]) -> None:
        """``storage`` 返回存储；``clock`` 目前只留给后续任务取当前时间。"""
        self._storage = storage
        self._clock = clock

    # ---- 通用 ----

    async def _list_all(self, scope: Scope, collection: str, *,
                        where: Mapping[str, Any] | None = None,
                        order_by: str | None = None) -> list[Document]:
        """翻页取出一个集合里符合条件的全部文档。"""
        docs: list[Document] = []
        after: str | None = None
        while True:
            page = await self._storage().documents.query(
                scope, collection, where=where, order_by=order_by, limit=_PAGE, after=after)
            docs.extend(page.items)
            if page.next_after is None:
                return docs
            after = page.next_after

    async def _upsert(self, scope: Scope, collection: str, id: str, body: dict[str, Any], *,
                      events: Sequence[PendingEvent], label: Label = OWNER_LABEL) -> Document:
        """按当前版本改写（没有就新建）；与别的写者争用时重试，至多 5 次。"""
        for _ in range(_RETRIES):
            try:
                async with self._storage().unit_of_work(scope) as uow:
                    old = await uow.documents.get(scope, collection, id)
                    doc = await uow.documents.put(
                        scope, collection, id, body, label=label,
                        expected_version=None if old is None else old.version)
                    _append_events(uow, events, label)
                return doc
            except VersionConflict:
                continue
        raise VersionConflict(f"{collection}/{id} 改写争用过多，重试 {_RETRIES} 次仍失败")

    async def _put_versioned(self, scope: Scope, collection: str, id: str,
                             body: dict[str, Any], *, expected_version: int | None,
                             events: Sequence[PendingEvent],
                             label: Label = OWNER_LABEL) -> Document:
        """按调用方给的期望版本写（None 为新建）；版本不符照实抛出。"""
        async with self._storage().unit_of_work(scope) as uow:
            doc = await uow.documents.put(scope, collection, id, body, label=label,
                                          expected_version=expected_version)
            _append_events(uow, events, label)
        return doc

    async def record_events(self, scope: Scope, events: Sequence[PendingEvent], *,
                            label: Label = OWNER_LABEL) -> None:
        """单开一个事务只写事件（归位等动作已在别的上下文落库，这里补管家的留痕）；空的不写。"""
        if not events:
            return
        async with self._storage().unit_of_work(scope) as uow:
            _append_events(uow, events, label)

    # ---- 消息 ----

    async def _write_numbered(self, scope: Scope,
                              write: Callable[[UnitOfWork, int], Awaitable[Any]]) -> Any:
        """在事务里领一个消息序号再写。

        只有序号计数器本身（或提交时）的版本冲突才重试，至多 5 次，仍失败抛 VersionConflict；
        ``write`` 里抛出的冲突（请求版本过期、消息 id 重复）是调用方的问题，立刻原样抛出。
        """
        for _ in range(_RETRIES):
            stage = "counter"
            result: Any = None
            try:
                async with self._storage().unit_of_work(scope) as uow:
                    counter = await uow.documents.get(scope, COUNTER, _COUNTER_ID)
                    n = 1 if counter is None else counter.body["n"] + 1
                    await uow.documents.put(
                        scope, COUNTER, _COUNTER_ID, {"n": n}, label=OWNER_LABEL,
                        expected_version=None if counter is None else counter.version)
                    stage = "write"
                    result = await write(uow, n)
                    stage = "commit"
                return result
            except VersionConflict:
                if stage == "write":
                    raise
                continue
        raise VersionConflict(f"消息序号争用过多，重试 {_RETRIES} 次仍失败")

    async def _index_message(self, scope: Scope, m: Message) -> None:
        """提交之后把消息放进全文索引。"""
        await self._storage().index.upsert(scope, CONVERSATION_NS, m.id, m.text,
                                         fields={"role": m.role, "at": m.at.isoformat()})

    @staticmethod
    async def _put_message(uow: UnitOfWork, scope: Scope, m: Message) -> Message:
        """写一条消息文档（新建）。"""
        await uow.documents.put(scope, MESSAGES, m.id, message_body(m), label=m.label,
                                expected_version=None)
        return m

    async def append_message(self, scope: Scope, message: Message, *,
                             events: Sequence[PendingEvent] = (),
                             request: RequestRecord | None = None) -> Message:
        """一个事务里领序号、写消息、写（或更新）请求、追加事件；提交后进索引。"""

        async def write(uow: UnitOfWork, n: int) -> Message:
            """事务内的写。"""
            stored = await self._put_message(uow, scope, replace(message, n=n))
            if request is not None:
                await uow.documents.put(
                    scope, REQUESTS, request_doc_id(request.request_id),
                    _request_body(request), label=OWNER_LABEL,
                    expected_version=None if request.version == 0 else request.version)
            _append_events(uow, events, message.label)
            return stored

        stored: Message = await self._write_numbered(scope, write)
        await self._index_message(scope, stored)
        return stored

    async def get_message(self, scope: Scope, message_id: str) -> Message | None:
        """按 id 读一条消息。"""
        doc = await self._storage().documents.get(scope, MESSAGES, message_id)
        return None if doc is None else message_from_body(doc.body)

    async def page(self, scope: Scope, *, before: str | None, limit: int) -> MessagePage:
        """最近的一页（正序交回）；``before`` 是消息 id，不认识抛 NotFoundError。"""
        where: dict[str, Any] | None = None
        if before is not None:
            anchor = await self.get_message(scope, before)
            if anchor is None:
                raise NotFoundError(f"没有消息 {before}")
            where = {"n": {"$lt": anchor.n}}
        # 多取一条，只为知道前面还有没有
        got = await self._storage().documents.query(scope, MESSAGES, where=where,
                                                  order_by="-n", limit=limit + 1)
        docs = got.items[:limit]
        items = tuple(message_from_body(d.body) for d in reversed(docs))
        more = len(got.items) > limit
        return MessagePage(items, items[0].id if items and more else None)

    async def recent(self, scope: Scope, *, limit: int) -> list[Message]:
        """最近 ``limit`` 条，按时间正序。"""
        return list((await self.page(scope, before=None, limit=limit)).items)

    async def search(self, scope: Scope, q: str, *, limit: int = 20) -> list[Message]:
        """全文检索以前的对话，按命中顺序交回；索引里有而文档已没有的条目跳过。"""
        hits = await self._storage().index.search(scope, CONVERSATION_NS, q, limit=limit)
        found = [await self.get_message(scope, h.id) for h in hits]
        return [m for m in found if m is not None]

    # ---- 请求幂等 ----

    async def get_request(self, scope: Scope, request_id: str) -> RequestRecord | None:
        """按 request_id 读请求记录。"""
        doc = await self._storage().documents.get(scope, REQUESTS, request_doc_id(request_id))
        return None if doc is None else _request_of(doc)

    async def _existing_claim(self, scope: Scope,
                              request_id: str) -> tuple[RequestRecord, Message] | None:
        """已有的认领：请求记录与当时写下的主人消息。"""
        record = await self.get_request(scope, request_id)
        if record is None:
            return None
        owner = await self.get_message(scope, record.owner_message_id)
        if owner is None:
            raise NotFoundError(f"请求 {request_id} 的主人消息 {record.owner_message_id} 丢了")
        return record, owner

    async def claim_request(self, scope: Scope, request_id: str, owner_message: Message, *,
                            events: Sequence[PendingEvent] = ()
                            ) -> tuple[RequestRecord, Message, bool]:
        """认领一次请求：同一事务里新建请求并写主人消息；已有就原样交回，第三项为 False。"""
        record = RequestRecord(request_id, owner_message.id, None, None, "queued", 0)

        async def write(uow: UnitOfWork, n: int) -> tuple[Message, Document]:
            """事务内：先看有没有人抢先认领，没有才写。"""
            key = request_doc_id(request_id)
            if await uow.documents.get(scope, REQUESTS, key) is not None:
                raise _RequestTaken
            doc = await uow.documents.put(scope, REQUESTS, key, _request_body(record),
                                          label=OWNER_LABEL, expected_version=None)
            stored = await self._put_message(uow, scope, replace(owner_message, n=n))
            _append_events(uow, events, owner_message.label)
            return stored, doc

        try:
            stored, doc = await self._write_numbered(scope, write)
        except _RequestTaken:
            taken = await self._existing_claim(scope, request_id)
            assert taken is not None  # 刚看见它存在
            return taken[0], taken[1], False
        except VersionConflict:
            # 序号争用耗尽；若其实是别人抢先认领了，就按已有的交回，否则照实抛
            taken = await self._existing_claim(scope, request_id)
            if taken is None:
                raise
            return taken[0], taken[1], False
        await self._index_message(scope, stored)
        return _request_of(doc), stored, True

    async def update_request(self, scope: Scope, record: RequestRecord) -> RequestRecord:
        """按记录里的版本改写请求；版本不符抛 VersionConflict。"""
        doc = await self._put_versioned(
            scope, REQUESTS, request_doc_id(record.request_id), _request_body(record),
            expected_version=record.version, events=())
        return _request_of(doc)

    async def unfinished_requests(self, scope: Scope) -> list[RequestRecord]:
        """还没办完（排队中或在办）的请求。"""
        docs = await self._list_all(scope, REQUESTS,
                                    where={"state": {"$in": ["queued", "working"]}})
        return [_request_of(d) for d in docs]

    # ---- 关注 ----

    async def get_concern(self, scope: Scope, id: str) -> ConcernRecord | None:
        """按 id 读一条关注。"""
        doc = await self._storage().documents.get(scope, CONCERNS, id)
        return None if doc is None else _concern_of(doc)

    async def put_concern(self, scope: Scope, rec: ConcernRecord, *,
                          events: Sequence[PendingEvent] = ()) -> ConcernRecord:
        """新建（version=0）或按版本改写一条关注，标签取记录自己的；返回带新版本的记录。"""
        doc = await self._put_versioned(
            scope, CONCERNS, rec.id, _concern_body(rec),
            expected_version=None if rec.version == 0 else rec.version, events=events,
            label=rec.label)
        return _concern_of(doc)

    async def concerns(self, scope: Scope, *,
                       include_dismissed: bool = False) -> list[ConcernRecord]:
        """全部关注，分高的在前；缺省不含已打发掉的。"""
        where = None if include_dismissed else {"dismissed": False}
        docs = await self._list_all(scope, CONCERNS, where=where, order_by="-score")
        return [_concern_of(d) for d in docs]

    async def surfaced_since(self, scope: Scope, since: datetime) -> set[str]:
        """自 ``since`` 起推给过主人的关注 id（用来做冷却）。"""
        docs = await self._list_all(
            scope, CONCERNS, where={"last_surfaced_at": {"$gte": _utc_iso(since)}})
        return {d.id for d in docs}

    # ---- 跟进 ----

    async def get_followup(self, scope: Scope, id: str) -> FollowUp | None:
        """按 id 读一条跟进。"""
        doc = await self._storage().documents.get(scope, FOLLOWUPS, id)
        return None if doc is None else _followup_of(doc)

    async def put_followup(self, scope: Scope, f: FollowUp, *,
                           events: Sequence[PendingEvent] = ()) -> None:
        """新建或覆盖一条跟进，标签取跟进自己的（跟进没有版本，以最后写的为准）。"""
        await self._upsert(scope, FOLLOWUPS, f.id, _followup_body(f), events=events,
                           label=f.label)

    async def followups(self, scope: Scope, *, state: str | None = None,
                        states: Sequence[str] | None = None) -> list[FollowUp]:
        """全部跟进，按下次时间升序；可按一个状态（``state``）或几个状态（``states``）过滤。"""
        where: dict[str, Any] | None = None
        if state is not None:
            where = {"state": state}
        elif states is not None:
            where = {"state": {"$in": list(states)}}
        docs = await self._list_all(scope, FOLLOWUPS, where=where, order_by="next_at")
        return [_followup_of(d) for d in docs]

    # ---- 魂与档案 ----

    async def get_soul(self, scope: Scope) -> Soul | None:
        """主人改过的魂；没改过返回 None（用默认的）。"""
        doc = await self._storage().documents.get(scope, SOULS, _SINGLETON_ID)
        if doc is None:
            return None
        return Soul(doc.body["text"], doc.version, doc.body["edited_by"])

    async def put_soul(self, scope: Scope, soul: Soul, *, expected_version: int | None,
                       events: Sequence[PendingEvent] = ()) -> Soul:
        """新建（None）或按版本改写魂；返回带新版本的魂。"""
        doc = await self._put_versioned(
            scope, SOULS, _SINGLETON_ID, {"text": soul.text, "edited_by": soul.edited_by},
            expected_version=expected_version, events=events)
        return Soul(soul.text, doc.version, soul.edited_by)

    async def delete_soul(self, scope: Scope, *, expected_version: int,
                          events: Sequence[PendingEvent] = ()) -> None:
        """删掉改过的魂，回到默认；版本不符抛 VersionConflict，没有抛 NotFound。"""
        async with self._storage().unit_of_work(scope) as uow:
            await uow.documents.delete(scope, SOULS, _SINGLETON_ID,
                                       expected_version=expected_version)
            _append_events(uow, events, OWNER_LABEL)

    async def get_profile(self, scope: Scope) -> ButlerProfile | None:
        """管家档案；还没存过返回 None。"""
        doc = await self._storage().documents.get(scope, PROFILES, _SINGLETON_ID)
        return None if doc is None else _profile_of(doc)

    async def put_profile(self, scope: Scope, p: ButlerProfile, *,
                          expected_version: int | None,
                          events: Sequence[PendingEvent] = ()) -> ButlerProfile:
        """新建（None）或按版本改写档案；返回带新版本的档案。"""
        doc = await self._put_versioned(scope, PROFILES, _SINGLETON_ID, _profile_body(p),
                                        expected_version=expected_version, events=events)
        return replace(p, version=doc.version)

    # ---- 一轮的进度 ----

    async def get_turn(self, scope: Scope, message_id: str) -> dict[str, Any] | None:
        """某条主人消息那一轮的进度；还没记过返回 None。"""
        doc = await self._storage().documents.get(scope, TURNS, message_id)
        return None if doc is None else dict(doc.body)

    async def put_turn(self, scope: Scope, message_id: str, body: Mapping[str, Any]) -> None:
        """改写某条主人消息那一轮的进度（只有引用，标主人）。"""
        await self._upsert(scope, TURNS, message_id, dict(body), events=())

    # ---- 晨报 ----

    async def brief_for(self, scope: Scope, local_date: date) -> dict[str, Any] | None:
        """某个当地日期的晨报正文；没有返回 None。"""
        doc = await self._storage().documents.get(scope, BRIEFS, local_date.isoformat())
        return None if doc is None else dict(doc.body)

    async def put_brief(self, scope: Scope, local_date: date, body: Mapping[str, Any], *,
                        events: Sequence[PendingEvent] = (),
                        label: Label = OWNER_LABEL) -> None:
        """写某天的晨报；同一天已有一份就抛 VersionConflict。"""
        await self._put_versioned(scope, BRIEFS, local_date.isoformat(), dict(body),
                                  expected_version=None, events=events, label=label)
