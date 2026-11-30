"""SQLite 的文档存储与事务：文档、事件、seq 在同一个 ``BEGIN IMMEDIATE`` 事务里提交。

事务进入时取写锁并开立即写事务，所以同一时刻只有一个写事务；版本冲突在写的当下就能判定
（约定 12 的「被串行」一支）。查询的 ``where`` 与排序翻成 SQL（见 ``where.py``），排序字段的
类型一致性检查覆盖所有满足 ``where`` 的行，而不只是当前页（约定 6）。
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal

from ulid import ULID

from server.kernel.events.envelope import EventEnvelope
from server.kernel.events.ports import check_types
from server.kernel.events.registry import validate_payload
from server.kernel.scope import Actor, Compartment, Label, OwnerId
from server.kernel.storage.ports import Document, NotFound, Page, VersionConflict
from server.kernel.storage.query import (
    check_limit,
    check_sort_kinds,
    decode_cursor,
    encode_cursor,
    parse_order_by,
    parse_where,
)
from server.kernel.storage.sqlite.connection import ActiveTx
from server.kernel.storage.sqlite.where import condition_sql, type_expr, value_expr

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Mapping

    import aiosqlite

    from server.kernel.events.envelope import EventAppender
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import DocumentStore
    from server.kernel.storage.query import Cursor, OrderBy
    from server.kernel.storage.sqlite.connection import SqliteDb

logger = logging.getLogger(__name__)

_WRITE_OUTSIDE_UOW = "storage.documents 只读：写必须经 storage.unit_of_work(scope)"
_KIND_SAMPLES: dict[str, Any] = {
    "integer": 0, "real": 0.0, "text": "", "true": True, "false": False, "array": [], "object": {},
}
"""``json_type`` 的结果对应的代表值，用来复用 ``check_sort_kinds``。"""


def dump_json(value: Any) -> str:
    """序列化成 JSON 文本；NaN / Infinity 与不可序列化的内容在这里就报错。"""
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def dump_label(label: Label) -> str:
    """标签存成 JSON 文本。"""
    return dump_json({
        "compartment": {"kind": label.compartment.kind, "realm_id": label.compartment.realm_id},
        "trust": label.trust, "sensitivity": label.sensitivity,
    })


def load_label(text: str) -> Label:
    """从 JSON 文本还原标签。"""
    raw = json.loads(text)
    comp = raw["compartment"]
    return Label(Compartment(comp["kind"], comp["realm_id"]), raw["trust"], raw["sensitivity"])


def _document(row: tuple[Any, ...]) -> Document:
    """一行（集合、id、版本、body、label、updated_at）还原成文档。"""
    return Document(row[0], row[1], row[2], json.loads(row[3]), load_label(row[4]),
                    datetime.fromisoformat(row[5]))


_DOC_COLUMNS = "collection, id, version, body, label, updated_at"


async def get_document(conn: aiosqlite.Connection, owner_id: OwnerId, collection: str,
                       id: str) -> Document | None:
    """按（主人，集合，id）读一条。"""
    cursor = await conn.execute(
        f"SELECT {_DOC_COLUMNS} FROM xp_documents "  # noqa: S608
        "WHERE owner_id = ? AND collection = ? AND id = ?", (owner_id, collection, id))
    row = await cursor.fetchone()
    return _document(tuple(row)) if row is not None else None


def _cursor_clause(order: OrderBy, cursor: Cursor) -> tuple[str, list[Any]]:
    """翻页游标之后的行：缺失与 null 视为最大（正序在最后，倒序在最前），同值按 id 正序。"""
    after_id = "id > ?"
    if order.field is None:
        return after_id, [cursor.id]
    v = value_expr(order.field)
    if cursor.value is None:
        if order.descending:
            return f"(({v} IS NULL AND {after_id}) OR {v} IS NOT NULL)", [cursor.id]
        return f"({v} IS NULL AND {after_id})", [cursor.id]
    op = "<" if order.descending else ">"
    nulls = "" if order.descending else f" OR {v} IS NULL"
    sql = f"({v} IS NOT NULL AND ({v} {op} ? OR ({v} = ? AND {after_id}))){nulls}"
    return sql, [cursor.value, cursor.value, cursor.id]


def _order_sql(order: OrderBy) -> str:
    """ORDER BY：缺失与 null 最大；倒序时同值仍按 id 正序。"""
    if order.field is None:
        return "id"
    v = value_expr(order.field)
    if order.descending:
        return f"{v} IS NULL DESC, {v} DESC, id"
    return f"{v} IS NULL, {v}, id"


async def _check_sort_types(conn: aiosqlite.Connection, field: str, base: str,
                            params: list[Any], cursor: Cursor | None) -> None:
    """排序字段的值类型检查，覆盖所有满足 where 的行（不只是当前页）。"""
    cur = await conn.execute(
        f"SELECT DISTINCT {type_expr(field)} FROM xp_documents WHERE {base}", params)  # noqa: S608
    samples = [_KIND_SAMPLES[r[0]] for r in await cur.fetchall() if r[0] in _KIND_SAMPLES]
    if cursor is not None:
        samples.append(cursor.value)
    check_sort_kinds(field, samples)


async def run_query(conn: aiosqlite.Connection, owner_id: OwnerId, collection: str,
                    where: Mapping[str, Any] | None, order_by: str | None, limit: int,
                    after: str | None) -> Page[Document]:
    """在一条连接上查一页文档。"""
    conditions = parse_where(where)
    order = parse_order_by(order_by)
    check_limit(limit)
    cursor = decode_cursor(order, after) if after is not None else None
    clauses, params = ["owner_id = ?", "collection = ?"], [owner_id, collection]
    for cond in conditions:
        sql, extra = condition_sql(cond)
        clauses.append(sql)
        params += extra
    base = " AND ".join(clauses)
    if order.field is not None and order.field != "id":
        await _check_sort_types(conn, order.field, base, params, cursor)
    page_params = list(params)
    if cursor is not None:
        sql, extra = _cursor_clause(order, cursor)
        base += f" AND {sql}"
        page_params += extra
    sort_value = value_expr(order.field) if order.field else "NULL"
    sort_type = type_expr(order.field) if order.field and order.field != "id" else "NULL"
    cur = await conn.execute(
        f"SELECT {_DOC_COLUMNS}, {sort_value}, {sort_type} FROM xp_documents "  # noqa: S608
        f"WHERE {base} ORDER BY {_order_sql(order)} LIMIT ?", [*page_params, limit + 1])
    rows = [tuple(r) for r in await cur.fetchall()]
    items = [_document(r) for r in rows[:limit]]
    next_after = None
    if len(rows) > limit:
        last = rows[limit - 1]
        value = last[6]
        if last[7] in ("true", "false"):
            value = last[7] == "true"  # json_extract 把 true 取成 1，游标要还原成布尔
        next_after = encode_cursor(order, value, last[1])
    return Page(items, next_after)


class SqliteReadOnlyDocuments:
    """``Storage.documents``：走只读连接读已提交的数据；写一律拒绝。"""

    def __init__(self, db: SqliteDb) -> None:
        """引用连接。"""
        self._db = db

    async def get(self, scope: Scope, collection: str, id: str) -> Document | None:
        """按 id 读一条已提交的文档。"""
        return await get_document(self._db.reader, scope.owner_id, collection, id)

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
        return await run_query(self._db.reader, scope.owner_id, collection, where, order_by,
                               limit, after)


class SqliteUnitOfWork:
    """SQLite 事务：进入时取写锁并 ``BEGIN IMMEDIATE``，退出时写事件、分配 seq 并提交。"""

    def __init__(self, db: SqliteDb, scope: Scope, now: Callable[[], datetime],
                 notify: Callable[[OwnerId, int], None]) -> None:
        """记录连接、作用域、时钟与提交通知。"""
        self._db = db
        self.scope = scope
        self._now = now
        self._notify = notify
        self._phase: Literal["new", "open", "closed"] = "new"
        self.tx = ActiveTx(db.writer, scope.owner_id)
        self._pending: list[tuple[str, dict[str, Any], Label, str | None, str | None]] = []
        self.documents: DocumentStore = _TxDocuments(self)
        self.events: EventAppender = _TxEvents(self)

    @property
    def conn(self) -> aiosqlite.Connection:
        """写连接。"""
        return self._db.writer

    def now(self) -> datetime:
        """当前时间。"""
        return self._now()

    def check(self, scope: Scope | None) -> None:
        """事务必须在进行中；给了作用域时必须是同一位主人。"""
        if self._phase != "open":
            raise RuntimeError("事务不在进行中：只能在 async with storage.unit_of_work(...) 里用")
        if scope is not None and scope.owner_id != self.scope.owner_id:
            raise ValueError("作用域与事务的主人不符：事务开给谁，就只能写谁的数据")

    async def __aenter__(self) -> SqliteUnitOfWork:
        """取写锁、开事务；一个事务对象只能进一次。"""
        if self._phase != "new":
            raise RuntimeError("同一个事务对象不能重复进入")
        if self._db.current_tx() is not None:
            raise RuntimeError("不支持嵌套事务：这个上下文已经开着一个 unit_of_work")
        await self._db.lock.acquire()
        try:
            await self._db.begin()
        except BaseException:
            self._db.lock.release()
            raise
        self.tx.is_open = True
        self._db.active.set(self.tx)
        self._phase = "open"
        return self

    async def __aexit__(self, *exc: object) -> None:
        """无异常提交，有异常回滚；不论怎样都释放写锁。"""
        failed = exc[0] is not None if exc else False
        self._phase = "closed"
        self.tx.is_open = False
        max_seq: int | None = None
        committed = cancelled = False
        try:
            if failed:
                await self._db.rollback()
            else:
                try:
                    max_seq = await self._write_events()
                    cancelled = await self._db.commit()
                    committed = True
                except BaseException:
                    await self._db.rollback()
                    raise
        finally:
            self._db.lock.release()
            if committed and max_seq is not None:
                self._notify(self.scope.owner_id, max_seq)  # 先通知，再做可能被取消的善后
            await self.tx.finish(committed)
        if cancelled:
            raise asyncio.CancelledError

    async def _write_events(self) -> int | None:
        """给登记的事件按主人分配连续 seq 并落库，返回最大 seq；没有事件返回 None。"""
        if not self._pending:
            return None
        owner_id, at = self.scope.owner_id, self._now().isoformat()
        seq = 0
        for type, payload, label, commission_id, causation_id in self._pending:
            cur = await self.conn.execute(
                "INSERT INTO xp_event_seq (owner_id, last_seq) VALUES (?, 1) "
                "ON CONFLICT (owner_id) DO UPDATE SET last_seq = last_seq + 1 "
                "RETURNING last_seq", (owner_id,))
            row = await cur.fetchone()
            assert row is not None
            seq = int(row[0])
            await self.conn.execute(
                "INSERT INTO xp_events (owner_id, seq, event_id, type, actor_kind, actor_id, "
                "label, at, commission_id, causation_id, payload) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (owner_id, seq, str(ULID()), type, self.scope.actor.kind, self.scope.actor.id,
                 dump_label(label), at, commission_id, causation_id, dump_json(payload)))
        return seq

    def add_event(self, type: str, payload: Mapping[str, Any], label: Label,
                  commission_id: str | None, causation_id: str | None) -> None:
        """登记一条事件；名字不合规、没登记、payload 不合模型都在这里抛错（事务随之回滚）。

        落下的是模型的 JSON 形状，立刻按 JSON 往返取副本。
        """
        self.check(None)
        copied = json.loads(dump_json(validate_payload(type, payload)))
        self._pending.append((type, copied, label, commission_id, causation_id))


class _TxEvents:
    """事务里的事件登记。"""

    def __init__(self, uow: SqliteUnitOfWork) -> None:
        """引用所属事务。"""
        self._uow = uow

    def append(self, type: str, payload: Mapping[str, Any], *, label: Label,
               commission_id: str | None = None, causation_id: str | None = None) -> None:
        """登记一条事件。"""
        self._uow.add_event(type, payload, label, commission_id, causation_id)


class _TxDocuments:
    """事务里的文档存储：直接读写写连接，读得到本事务没提交的改动。"""

    def __init__(self, uow: SqliteUnitOfWork) -> None:
        """引用所属事务。"""
        self._uow = uow

    async def get(self, scope: Scope, collection: str, id: str) -> Document | None:
        """按 id 读。"""
        self._uow.check(scope)
        return await get_document(self._uow.conn, scope.owner_id, collection, id)

    async def put(self, scope: Scope, collection: str, id: str, body: dict[str, Any], *,
                  label: Label, expected_version: int | None) -> Document:
        """新建或改写；版本校验与写在同一个写事务里，是串行的。"""
        self._uow.check(scope)
        text = dump_json(body)
        current = await get_document(self._uow.conn, scope.owner_id, collection, id)
        if expected_version is None and current is not None:
            raise VersionConflict(f"文档 {collection}/{id} 已存在")
        if expected_version is not None:
            if current is None:
                raise NotFound(f"文档 {collection}/{id} 不存在")
            if current.version != expected_version:
                raise VersionConflict(f"文档 {collection}/{id} 版本是 {current.version}，"
                                      f"不是 {expected_version}")
        version = 1 if current is None else current.version + 1
        at = self._uow.now()
        self._uow.check(scope)  # 上面读过一次，写之前再确认事务还开着
        await self._uow.conn.execute(
            "INSERT INTO xp_documents (owner_id, collection, id, version, body, label, "
            "updated_at) VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT (owner_id, collection, id) "
            "DO UPDATE SET version = excluded.version, body = excluded.body, "
            "label = excluded.label, updated_at = excluded.updated_at",
            (scope.owner_id, collection, id, version, text, dump_label(label), at.isoformat()))
        return Document(collection, id, version, json.loads(text), label, at)

    async def delete(self, scope: Scope, collection: str, id: str, *,
                     expected_version: int) -> None:
        """真删。"""
        self._uow.check(scope)
        current = await get_document(self._uow.conn, scope.owner_id, collection, id)
        if current is None:
            raise NotFound(f"文档 {collection}/{id} 不存在")
        if current.version != expected_version:
            raise VersionConflict(f"文档 {collection}/{id} 版本是 {current.version}，"
                                  f"不是 {expected_version}")
        self._uow.check(scope)
        await self._uow.conn.execute(
            "DELETE FROM xp_documents WHERE owner_id = ? AND collection = ? AND id = ?",
            (scope.owner_id, collection, id))

    async def query(self, scope: Scope, collection: str, *,
                    where: Mapping[str, Any] | None = None, order_by: str | None = None,
                    limit: int = 100, after: str | None = None) -> Page[Document]:
        """查询，看得到本事务没提交的改动。"""
        self._uow.check(scope)
        return await run_query(self._uow.conn, scope.owner_id, collection, where, order_by,
                               limit, after)


async def read_events(conn: aiosqlite.Connection, scope: Scope, *, after_seq: int,
                      limit: int, types: Collection[str] | None) -> list[EventEnvelope]:
    """读某主人 ``after_seq`` 之后的事件，按 seq 升序；``types`` 先经 ``check_types`` 校验。"""
    check_limit(limit)
    wanted = check_types(types)
    sql = ("SELECT seq, event_id, type, actor_kind, actor_id, label, at, commission_id, "
           "causation_id, payload FROM xp_events WHERE owner_id = ? AND seq > ?")
    params: list[Any] = [scope.owner_id, after_seq]
    if wanted is not None:
        sql += f" AND type IN ({', '.join('?' * len(wanted))})"
        params += list(wanted)
    cur = await conn.execute(sql + " ORDER BY seq LIMIT ?", [*params, limit])
    return [EventEnvelope(r[1], scope.owner_id, r[0], r[2], Actor(r[3], r[4]), load_label(r[5]),
                          datetime.fromisoformat(r[6]), r[7], r[8], json.loads(r[9]))
            for r in await cur.fetchall()]
