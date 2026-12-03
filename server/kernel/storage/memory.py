"""存储端口的内存实现：进程内、测试与本地试跑用，行为与 SQLite、Postgres 实现一致。

事务把改动攒在本地，``__aexit__`` 无异常时在一步之内（中间没有 await）校验版本并整体应用，
所以并发的协程之间天然串行；``seq`` 在这一步按主人分配，回滚不占号。
"""

from __future__ import annotations

import functools
import json
import logging
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal

from ulid import ULID

from server.kernel.events.envelope import EventEnvelope
from server.kernel.events.ports import check_types
from server.kernel.events.registry import validate_payload
from server.kernel.storage.ports import (
    BlobRef,
    Document,
    Hit,
    NotFound,
    Page,
    StoredBlob,
    VersionConflict,
)
from server.kernel.storage.query import (
    Condition,
    Cursor,
    OrderBy,
    check_limit,
    check_sort_kinds,
    decode_cursor,
    encode_cursor,
    json_kind,
    parse_order_by,
    parse_where,
)

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable, Collection, Iterable, Mapping

    from server.kernel.events.envelope import EventAppender
    from server.kernel.events.ports import EventReader
    from server.kernel.scope import Label, OwnerId, Scope
    from server.kernel.storage.ports import (
        BlobStore,
        DocumentStore,
        OwnerInventory,
        Storage,
        TextIndex,
    )

logger = logging.getLogger(__name__)

_DocKey = tuple[str, str]
"""文档在一位主人名下的键：（集合，id）。"""

_SortKey = tuple[bool, Any, str]
"""排序键：（排序值是否缺失，排序值，id）。"""


def _json_copy(value: Any) -> Any:
    """按 JSON 往返复制一份：既断开引用，也拦下不能 JSON 序列化的内容。"""
    return json.loads(json.dumps(value, allow_nan=False))


def _copy_doc(doc: Document) -> Document:
    """返回给调用方的文档副本，改它不影响存着的。"""
    return replace(doc, body=_json_copy(doc.body))


# ---- 查询求值 ----


def _field_of(doc: Document, name: str) -> tuple[bool, Any]:
    """取字段：返回（是否存在且非 null，值）。``id`` 指文档 id。"""
    if name == "id":
        return True, doc.id
    value = doc.body.get(name)
    return value is not None, value


def _same_kind(a: Any, b: Any) -> bool:
    """两个值是否同一种 JSON 类型（布尔不算数字）；只有同类才比较。"""
    return json_kind(a) == json_kind(b)


_RANGE_TESTS: dict[str, Callable[[Any, Any], bool]] = {
    "$lt": lambda a, b: bool(a < b),
    "$lte": lambda a, b: bool(a <= b),
    "$gt": lambda a, b: bool(a > b),
    "$gte": lambda a, b: bool(a >= b),
}


def _matches(doc: Document, cond: Condition) -> bool:
    """一条文档是否满足一条条件；字段缺失只匹配 ``{"f": None}``。"""
    present, value = _field_of(doc, cond.field)
    if cond.op == "$eq" and cond.value is None:
        return not present
    if not present:
        return False
    if cond.op == "$eq":
        return _same_kind(value, cond.value) and bool(value == cond.value)
    if cond.op == "$in":
        return any(_same_kind(value, item) and value == item for item in cond.value)
    return _same_kind(value, cond.value) and _RANGE_TESTS[cond.op](value, cond.value)


def _sort_key(doc: Document, order: OrderBy) -> _SortKey:
    """文档的排序键；不指定排序字段时只按 id。"""
    if order.field is None:
        return (True, None, doc.id)
    present, value = _field_of(doc, order.field)
    return (not present, value, doc.id)


def _compare(a: _SortKey, b: _SortKey, descending: bool) -> int:
    """比较两个排序键：缺失视为最大；主键按方向比，同值按 id 正序。"""
    a_null, a_value, a_id = a
    b_null, b_value, b_id = b
    if a_null or b_null:
        primary = int(a_null) - int(b_null)
    else:
        primary = int(a_value > b_value) - int(a_value < b_value)
    if descending:
        primary = -primary
    if primary:
        return primary
    return int(a_id > b_id) - int(a_id < b_id)


def _run_query(docs: Iterable[Document], where: Mapping[str, Any] | None,
               order_by: str | None, limit: int, after: str | None) -> Page[Document]:
    """在一组文档上求值一次查询：过滤、排序、按游标翻页。"""
    conditions = parse_where(where)
    order = parse_order_by(order_by)
    check_limit(limit)
    cursor: Cursor | None = decode_cursor(order, after) if after is not None else None
    selected = [d for d in docs if all(_matches(d, c) for c in conditions)]
    keyed = [(_sort_key(d, order), d) for d in selected]
    if order.field is not None:
        cursor_values = [cursor.value] if cursor is not None else []
        check_sort_kinds(order.field, [k[1] for k, _ in keyed] + cursor_values)
    if cursor is not None:
        mark: _SortKey = (cursor.value is None, cursor.value, cursor.id)
        keyed = [(k, d) for k, d in keyed if _compare(k, mark, order.descending) > 0]

    def by_key(x: tuple[_SortKey, Document], y: tuple[_SortKey, Document]) -> int:
        """按排序键比较两条（带文档的）记录。"""
        return _compare(x[0], y[0], order.descending)

    keyed.sort(key=functools.cmp_to_key(by_key))
    window = keyed[: limit + 1]
    items = [_copy_doc(d) for _, d in window[:limit]]
    next_after = None
    if len(window) > limit:
        last_key = window[limit - 1][0]
        next_after = encode_cursor(order, None if last_key[0] else last_key[1], last_key[2])
    return Page(items, next_after)


# ---- 共享状态 ----


@dataclass
class _PendingEvent:
    """事务里登记、还没分配 seq 的事件。"""

    type: str
    payload: dict[str, Any]
    label: Label
    commission_id: str | None
    causation_id: str | None


@dataclass
class _State:
    """所有主人的已提交数据。"""

    docs: dict[OwnerId, dict[_DocKey, Document]] = field(default_factory=dict)
    events: dict[OwnerId, list[EventEnvelope]] = field(default_factory=dict)
    last_seq: dict[OwnerId, int] = field(default_factory=dict)

    def owner_docs(self, owner_id: OwnerId) -> dict[_DocKey, Document]:
        """某主人的文档表（只读用，不存在时给空表且不登记）。"""
        return self.docs.get(owner_id, {})


_WRITE_OUTSIDE_UOW = "storage.documents 只读：写必须经 storage.unit_of_work(scope)"


class _ReadOnlyDocuments:
    """``Storage.documents``：只读查询已提交的数据；写一律拒绝。"""

    def __init__(self, state: _State) -> None:
        """引用共享状态。"""
        self._state = state

    async def get(self, scope: Scope, collection: str, id: str) -> Document | None:
        """按 id 读一条已提交的文档。"""
        doc = self._state.owner_docs(scope.owner_id).get((collection, id))
        return _copy_doc(doc) if doc is not None else None

    async def put(self, scope: Scope, collection: str, id: str, body: dict[str, Any], *,
                  label: Label, expected_version: int | None) -> Document:
        """拒绝：写必须经事务。"""
        raise RuntimeError(_WRITE_OUTSIDE_UOW)

    async def delete(self, scope: Scope, collection: str, id: str, *,
                     expected_version: int) -> None:
        """拒绝：写必须经事务。"""
        raise RuntimeError(_WRITE_OUTSIDE_UOW)

    async def query(self, scope: Scope, collection: str, *,
                    where: Mapping[str, Any] | None = None, order_by: str | None = None,
                    limit: int = 100, after: str | None = None) -> Page[Document]:
        """查已提交的文档。"""
        docs = self._state.owner_docs(scope.owner_id)
        in_collection = (d for (c, _), d in docs.items() if c == collection)
        return _run_query(in_collection, where, order_by, limit, after)


# ---- 事务 ----


class _UnitOfWorkDocuments:
    """事务里的文档存储：改动先攒在本地，读时叠在已提交数据之上。"""

    def __init__(self, uow: MemoryUnitOfWork) -> None:
        """引用所属事务。"""
        self._uow = uow
        self.pending: dict[_DocKey, Document | None] = {}
        self.base_versions: dict[_DocKey, int | None] = {}

    def _committed(self) -> dict[_DocKey, Document]:
        """本事务主人的已提交文档。"""
        return self._uow.state.owner_docs(self._uow.scope.owner_id)

    def _current(self, key: _DocKey) -> Document | None:
        """事务视角下的当前文档：本地改动优先。"""
        if key in self.pending:
            return self.pending[key]
        return self._committed().get(key)

    def _touch(self, key: _DocKey) -> None:
        """第一次改某条时记下它已提交的版本，提交时据此判断有没有被别人抢先改。"""
        if key not in self.base_versions:
            doc = self._committed().get(key)
            self.base_versions[key] = doc.version if doc is not None else None

    async def get(self, scope: Scope, collection: str, id: str) -> Document | None:
        """按 id 读，看得到本事务没提交的改动。"""
        self._uow.check(scope)
        doc = self._current((collection, id))
        return _copy_doc(doc) if doc is not None else None

    async def put(self, scope: Scope, collection: str, id: str, body: dict[str, Any], *,
                  label: Label, expected_version: int | None) -> Document:
        """新建或改写，先在事务视角下校验版本。"""
        self._uow.check(scope)
        stored_body = _json_copy(body)
        key = (collection, id)
        current = self._current(key)
        if expected_version is None and current is not None:
            raise VersionConflict(f"文档 {collection}/{id} 已存在")
        if expected_version is not None:
            if current is None:
                raise NotFound(f"文档 {collection}/{id} 不存在")
            if current.version != expected_version:
                raise VersionConflict(f"文档 {collection}/{id} 版本是 {current.version}，"
                                      f"不是 {expected_version}")
        version = 1 if current is None else current.version + 1
        doc = Document(collection, id, version, stored_body, label, self._uow.now())
        self._touch(key)
        self.pending[key] = doc
        return _copy_doc(doc)

    async def delete(self, scope: Scope, collection: str, id: str, *,
                     expected_version: int) -> None:
        """真删，先在事务视角下校验版本。"""
        self._uow.check(scope)
        key = (collection, id)
        current = self._current(key)
        if current is None:
            raise NotFound(f"文档 {collection}/{id} 不存在")
        if current.version != expected_version:
            raise VersionConflict(f"文档 {collection}/{id} 版本是 {current.version}，"
                                  f"不是 {expected_version}")
        self._touch(key)
        self.pending[key] = None

    async def query(self, scope: Scope, collection: str, *,
                    where: Mapping[str, Any] | None = None, order_by: str | None = None,
                    limit: int = 100, after: str | None = None) -> Page[Document]:
        """查询，看得到本事务没提交的改动。"""
        self._uow.check(scope)
        merged = {k: d for k, d in self._committed().items() if k[0] == collection}
        for key, doc in self.pending.items():
            if key[0] != collection:
                continue
            if doc is None:
                merged.pop(key, None)
            else:
                merged[key] = doc
        return _run_query(merged.values(), where, order_by, limit, after)


class _UnitOfWorkEvents:
    """事务里的事件登记：提交时才分配 seq。"""

    def __init__(self, uow: MemoryUnitOfWork) -> None:
        """引用所属事务。"""
        self._uow = uow
        self.pending: list[_PendingEvent] = []

    def append(self, type: str, payload: Mapping[str, Any], *, label: Label,
               commission_id: str | None = None, causation_id: str | None = None) -> None:
        """登记一条事件；名字不合规、没登记、payload 不合模型都在这里抛错（事务随之回滚）。"""
        self._uow.check(None)
        body = _json_copy(validate_payload(type, payload))
        self.pending.append(_PendingEvent(type, body, label, commission_id, causation_id))


class MemoryUnitOfWork:
    """内存事务：``__aexit__`` 无异常时整体提交，有异常时整体丢弃。"""

    def __init__(self, storage: MemoryStorage, scope: Scope) -> None:
        """记录所属存储与作用域。"""
        self._storage = storage
        self.scope = scope
        self.state = storage.state
        self._phase: Literal["new", "open", "closed"] = "new"
        self.blob_ops: dict[tuple[OwnerId, str], _Blob | None] = {}
        self.index_ops: list[Callable[[], None]] = []
        # 对外按端口类型暴露（Protocol 的可写属性是不变的）；提交时用私有的具体对象
        self._documents = _UnitOfWorkDocuments(self)
        self._events = _UnitOfWorkEvents(self)
        self.documents: DocumentStore = self._documents
        self.events: EventAppender = self._events

    @property
    def is_open(self) -> bool:
        """事务是否仍在进行中。"""
        return self._phase == "open"

    def now(self) -> datetime:
        """当前时间（取自存储的时钟）。"""
        return self._storage.now()

    def check(self, scope: Scope | None, owner_id: OwnerId | None = None) -> None:
        """事务必须在进行中；给了作用域（或主人 id）时必须是同一位主人。"""
        if self._phase != "open":
            raise RuntimeError("事务不在进行中：只能在 async with storage.unit_of_work(...) 里用")
        who = scope.owner_id if scope is not None else owner_id
        if who is not None and who != self.scope.owner_id:
            raise ValueError("作用域与事务的主人不符：事务开给谁，就只能写谁的数据")

    async def __aenter__(self) -> MemoryUnitOfWork:
        """开始事务；一个事务只能进一次。"""
        if self._phase != "new":
            raise RuntimeError("同一个事务对象不能重复进入")
        if self._storage.current_uow() is not None:
            raise RuntimeError("不支持嵌套事务：这个上下文已经开着一个 unit_of_work")
        self._storage.active.set(self)
        self._phase = "open"
        return self

    async def __aexit__(self, *exc: object) -> None:
        """无异常提交，有异常回滚。"""
        failed = exc[0] is not None if exc else False
        self._phase = "closed"
        if failed:
            return
        max_seq = self._storage.commit(self.scope, self._documents, self._events.pending)
        self._storage.apply_side_data(self)
        if max_seq is not None:
            self._storage.notify(self.scope.owner_id, max_seq)


# ---- 二进制对象与全文检索 ----


@dataclass(frozen=True)
class _Blob:
    """存着的一个二进制对象。"""

    data: bytes
    content_type: str
    label: Label


class _MemoryBlobs:
    """内存版二进制对象存储，按主人隔离。"""

    def __init__(self, current: Callable[[], MemoryUnitOfWork | None]) -> None:
        """空存储；``current`` 给出当前上下文里开着的事务（没有则 None）。"""
        self._blobs: dict[tuple[OwnerId, str], _Blob] = {}
        self._current = current

    def _lookup(self, owner_id: OwnerId, key: str) -> _Blob | None:
        """当前视角下的对象：事务里先看本事务没提交的改动。"""
        uow = self._current()
        if uow is not None and (owner_id, key) in uow.blob_ops:
            return uow.blob_ops[(owner_id, key)]
        return self._blobs.get((owner_id, key))

    def _write(self, owner_id: OwnerId, key: str, blob: _Blob | None) -> None:
        """事务里记进事务（提交时才生效），事务外立刻生效；事务开给别的主人抛 ``ValueError``。"""
        uow = self._current()
        if uow is not None:
            uow.check(None, owner_id)
            uow.blob_ops[(owner_id, key)] = blob
        elif blob is None:
            self._blobs.pop((owner_id, key), None)
        else:
            self._blobs[(owner_id, key)] = blob

    def stored_of(self, owner_id: OwnerId) -> list[StoredBlob]:
        """某主人已提交的全部对象，按 key 升序。"""
        return [StoredBlob(BlobRef(key, len(blob.data), blob.content_type), blob.label)
                for (owner, key), blob in sorted(self._blobs.items()) if owner == owner_id]

    def apply(self, ops: dict[tuple[OwnerId, str], _Blob | None]) -> None:
        """事务提交时落下它攒的对象改动。"""
        for (owner_id, key), blob in ops.items():
            if blob is None:
                self._blobs.pop((owner_id, key), None)
            else:
                self._blobs[(owner_id, key)] = blob

    async def put(self, scope: Scope, key: str, data: bytes, *, content_type: str,
                  label: Label) -> BlobRef:
        """存一个对象；同一主人同名覆盖。事务里随事务提交或回滚。"""
        self._write(scope.owner_id, key, _Blob(bytes(data), content_type, label))
        return BlobRef(key, len(data), content_type)

    async def get(self, scope: Scope, ref: BlobRef) -> bytes:
        """读一个对象；不存在抛 NotFound。"""
        blob = self._lookup(scope.owner_id, ref.key)
        if blob is None:
            raise NotFound(f"对象 {ref.key} 不存在")
        return blob.data

    async def delete(self, scope: Scope, ref: BlobRef) -> None:
        """删一个对象；不存在抛 NotFound。"""
        uow = self._current()
        if uow is not None:
            uow.check(None, scope.owner_id)
        if self._lookup(scope.owner_id, ref.key) is None:
            raise NotFound(f"对象 {ref.key} 不存在")
        self._write(scope.owner_id, ref.key, None)


class _MemoryIndex:
    """内存版全文检索：对正文做不分大小写的子串匹配，空白分开的每个词都要命中。"""

    def __init__(self, current: Callable[[], MemoryUnitOfWork | None]) -> None:
        """空索引；``current`` 给出当前上下文里开着的事务（没有则 None）。"""
        self._entries: dict[tuple[OwnerId, str], dict[str, tuple[str, dict[str, str]]]] = {}
        self._current = current

    def _run(self, owner_id: OwnerId, op: Callable[[], None]) -> None:
        """事务里把改动记进事务（提交时才生效），事务外立刻生效；事务开给别的主人抛 ``ValueError``。"""
        uow = self._current()
        if uow is not None:
            uow.check(None, owner_id)
            uow.index_ops.append(op)
        else:
            op()

    async def upsert(self, scope: Scope, namespace: str, id: str, text: str, *,
                     fields: Mapping[str, str]) -> None:
        """建或替换一条索引；事务里随事务提交或回滚。"""
        entry = (text, dict(fields))

        def apply() -> None:
            """落下这条索引。"""
            self._entries.setdefault((scope.owner_id, namespace), {})[id] = entry

        self._run(scope.owner_id, apply)

    async def search(self, scope: Scope, namespace: str, query: str, *,
                     limit: int = 20) -> list[Hit]:
        """检索；分数是各词出现次数之和，同分按 id 正序。"""
        check_limit(limit)
        terms = query.casefold().split()
        if not terms:
            raise ValueError("检索词不能为空")
        hits: list[Hit] = []
        for id, (text, fields) in self._entries.get((scope.owner_id, namespace), {}).items():
            folded = text.casefold()
            if all(term in folded for term in terms):
                score = float(sum(folded.count(term) for term in terms))
                hits.append(Hit(id, score, dict(fields)))
        hits.sort(key=lambda h: (-h.score, h.id))
        return hits[:limit]

    def entries_of(self, owner_id: OwnerId) -> list[tuple[str, str]]:
        """某主人已提交的全部索引条目（命名空间，id），升序。"""
        return sorted((namespace, id) for (owner, namespace), entries in self._entries.items()
                      if owner == owner_id for id in entries)

    async def remove(self, scope: Scope, namespace: str, id: str) -> None:
        """删一条索引；不存在是空操作（索引是派生数据，事件处理器要能重复执行）。"""

        def apply() -> None:
            """删掉这条索引。"""
            self._entries.get((scope.owner_id, namespace), {}).pop(id, None)

        self._run(scope.owner_id, apply)


# ---- 存储 ----


class MemoryStorage:
    """存储端口的内存实现。"""

    def __init__(self, *, clock: Callable[[], datetime] | None = None) -> None:
        """可注入时钟（须返回带时区的时间）；不注入就用 UTC 当前时间。"""
        self._clock = clock or (lambda: datetime.now(UTC))
        self.state = _State()
        self.active: ContextVar[MemoryUnitOfWork | None] = ContextVar("xp_memory_uow", default=None)
        """当前上下文（含它派生的子任务）里的事务；同一上下文不能嵌套开事务。"""
        self._listeners: list[Callable[[OwnerId, int], None]] = []
        self.documents: DocumentStore = _ReadOnlyDocuments(self.state)
        self._blob_impl = _MemoryBlobs(self.current_uow)
        self.blobs: BlobStore = self._blob_impl
        self._index_impl = _MemoryIndex(self.current_uow)
        self.index: TextIndex = self._index_impl

    def current_uow(self) -> MemoryUnitOfWork | None:
        """当前上下文里仍开着的事务；没有或已结束返回 None。"""
        uow = self.active.get()
        return uow if uow is not None and uow.is_open else None

    def now(self) -> datetime:
        """当前时间。"""
        return self._clock()

    def unit_of_work(self, scope: Scope) -> MemoryUnitOfWork:
        """开一个事务。"""
        return MemoryUnitOfWork(self, scope)

    async def owners(self) -> AsyncIterator[OwnerId]:
        """有文档或事件的主人，按 id 排序。"""
        with_docs = {o for o, docs in self.state.docs.items() if docs}
        with_events = {o for o, events in self.state.events.items() if events}
        for owner_id in sorted(with_docs | with_events):
            yield owner_id

    def on_commit(self, listener: Callable[[OwnerId, int], None]) -> None:
        """登记提交回调。"""
        self._listeners.append(listener)

    def commit(self, scope: Scope, documents: _UnitOfWorkDocuments,
               pending_events: list[_PendingEvent]) -> int | None:
        """校验版本并整体应用一个事务；返回本次最大 seq，没有事件时返回 None。

        整个函数里没有 await，在事件循环里是原子的。
        """
        owner_id = scope.owner_id
        committed = self.state.owner_docs(owner_id)
        for key, base in documents.base_versions.items():
            doc = committed.get(key)
            if (doc.version if doc is not None else None) != base:
                raise VersionConflict(f"文档 {key[0]}/{key[1]} 在本事务期间被改过")
        if documents.pending:
            table = self.state.docs.setdefault(owner_id, {})
            for key, maybe_doc in documents.pending.items():
                if maybe_doc is None:
                    table.pop(key, None)
                else:
                    table[key] = maybe_doc
        if not pending_events:
            return None
        return self._append_events(scope, pending_events)

    def _append_events(self, scope: Scope, pending_events: list[_PendingEvent]) -> int:
        """给事件按主人分配连续的 seq 并落下，返回最大 seq。"""
        owner_id = scope.owner_id
        seq = self.state.last_seq.get(owner_id, 0)
        log = self.state.events.setdefault(owner_id, [])
        at = self.now()
        for event in pending_events:
            seq += 1
            log.append(EventEnvelope(str(ULID()), owner_id, seq, event.type, scope.actor,
                                     event.label, at, event.commission_id, event.causation_id,
                                     event.payload))
        self.state.last_seq[owner_id] = seq
        return seq

    def apply_side_data(self, uow: MemoryUnitOfWork) -> None:
        """提交成功后落下事务攒的对象与索引改动（没有 await，与文档同一步）。"""
        self._blob_impl.apply(uow.blob_ops)
        for op in uow.index_ops:
            op()

    def notify(self, owner_id: OwnerId, max_seq: int) -> None:
        """提交后回调各监听者；某个监听者出错只记日志，不影响已提交的事务与其他监听者。"""
        for listener in list(self._listeners):
            try:
                listener(owner_id, max_seq)
            except Exception:
                logger.exception("提交回调出错（主人 %s，seq %s）", owner_id, max_seq)

    # ---- OwnerInventory：只给导出与注销用 ----

    async def collections(self, scope: Scope) -> list[str]:
        """这位主人有文档的集合，升序。"""
        return sorted({collection for collection, _ in self.state.owner_docs(scope.owner_id)})

    async def index_entries(self, scope: Scope) -> list[tuple[str, str]]:
        """这位主人的全部索引条目，升序。"""
        return self._index_impl.entries_of(scope.owner_id)

    async def stored_blobs(self, scope: Scope) -> list[StoredBlob]:
        """这位主人的全部对象，按 key 升序。"""
        return self._blob_impl.stored_of(scope.owner_id)

    async def erase_events(self, scope: Scope) -> None:
        """删掉这位主人的全部事件与序号。"""
        self.state.events.pop(scope.owner_id, None)
        self.state.last_seq.pop(scope.owner_id, None)

    async def read(self, scope: Scope, *, after_seq: int = 0, limit: int = 500,
                   types: Collection[str] | None = None) -> list[EventEnvelope]:
        """``EventReader``：读某主人 ``after_seq`` 之后的事件，按 seq 升序。"""
        check_limit(limit)
        wanted = check_types(types)
        selected = [
            replace(e, payload=_json_copy(e.payload))
            for e in self.state.events.get(scope.owner_id, [])
            if e.seq > after_seq and (wanted is None or e.type in wanted)
        ]
        return selected[:limit]


if TYPE_CHECKING:

    def _conforms(storage: MemoryStorage) -> Storage:
        """静态检查：``MemoryStorage`` 满足 ``Storage`` 端口（门禁的 mypy 不查 tests/）。"""
        return storage

    def _conforms_reader(storage: MemoryStorage) -> EventReader:
        """静态检查：``MemoryStorage`` 满足 ``EventReader`` 端口。"""
        return storage

    def _conforms_inventory(storage: MemoryStorage) -> OwnerInventory:
        """静态检查：``MemoryStorage`` 满足 ``OwnerInventory``。"""
        return storage
