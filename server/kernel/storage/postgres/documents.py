"""Postgres 的文档存储与事务：文档、事件、seq 在同一个 READ COMMITTED 事务里提交。

版本冲突用乐观锁判定（约定 2、12）：

- 新建：``INSERT … ON CONFLICT (owner_id, collection, id) DO NOTHING RETURNING version``，
  没有返回行就是已存在 → ``VersionConflict``。并发的同键插入会等对方提交或回滚后再判定。
- 改写与删除：``UPDATE / DELETE … WHERE … AND version = $n RETURNING version``；影响 0 行时再查
  一次（本主人名下）是否存在：不存在 → ``NotFound``，存在 → ``VersionConflict``。并发事务改同一行时，
  后到的那条语句等前一个事务提交，再按提交后的版本重新判定 ``WHERE``，所以不会丢更新。

主键都以 ``owner_id`` 开头，别的主人的同 id 文档既不冲突也查不到（约定 1、2）。预期之内的结果
（已存在、版本不符、不存在）都不靠库报错来判定：Postgres 里一条语句报错会让整个事务中止。

``seq`` 在提交前一步分配：``INSERT INTO event_seq … ON CONFLICT (owner_id) DO UPDATE SET
last_seq = last_seq + n RETURNING last_seq``，这一行的行锁把同一主人的提交串起来，回滚不占号
（约定 13）。查询的 where 与排序翻成 SQL 见 ``sql.py``；排序字段的类型检查覆盖所有满足 where 的行
（约定 6）：事务外的读在一个 REPEATABLE READ 只读事务里做，检查与取页看同一个快照。
"""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING, Any, Literal

from ulid import ULID

from server.kernel.events.envelope import EventEnvelope
from server.kernel.events.ports import check_types
from server.kernel.events.registry import validate_payload
from server.kernel.scope import Actor, Compartment, Label, OwnerId
from server.kernel.storage.ports import Document, NotFound, Page, VersionConflict
from server.kernel.storage.postgres.sql import (
    Params,
    check_params,
    condition_sql,
    cursor_sql,
    dump_json,
    order_sql,
    sort_kind,
    type_expr,
)
from server.kernel.storage.query import (
    check_limit,
    decode_cursor,
    encode_cursor,
    parse_order_by,
    parse_where,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Collection, Mapping
    from datetime import datetime

    from server.kernel.events.envelope import EventAppender
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import DocumentStore
    from server.kernel.storage.postgres.connection import PgDb, PgTx, Tables

    Fetch = Callable[..., Awaitable[list[Any]]]

_WRITE_OUTSIDE_UOW = "storage.documents 只读：写必须经 storage.unit_of_work(scope)"
_DOC_COLUMNS = "collection, id, version, body::text AS body, label::text AS label, updated_at"


def dump_label(label: Label) -> str:
    """标签存成 JSON 文本（列是 jsonb）。"""
    return dump_json({
        "compartment": {"kind": label.compartment.kind, "realm_id": label.compartment.realm_id},
        "trust": label.trust, "sensitivity": label.sensitivity,
    })


def load_label(text: str) -> Label:
    """从 JSON 文本还原标签。"""
    raw = json.loads(text)
    comp = raw["compartment"]
    return Label(Compartment(comp["kind"], comp["realm_id"]), raw["trust"], raw["sensitivity"])


def _document(row: Any) -> Document:
    """一行还原成文档；body 每次都从文本重新解析，返回的是副本。"""
    return Document(row["collection"], row["id"], row["version"], json.loads(row["body"]),
                    load_label(row["label"]), row["updated_at"])


async def get_document(fetch: Fetch, tables: Tables, owner_id: OwnerId, collection: str,
                       id: str) -> Document | None:
    """按（主人，集合，id）读一条。"""
    rows = await fetch(
        f"SELECT {_DOC_COLUMNS} FROM {tables.documents} "  # noqa: S608
        "WHERE owner_id = $1 AND collection = $2 AND id = $3", owner_id, collection, id)
    return _document(rows[0]) if rows else None


async def run_query(fetch: Fetch, tables: Tables, owner_id: OwnerId, collection: str,
                    where: Mapping[str, Any] | None, order_by: str | None, limit: int,
                    after: str | None) -> Page[Document]:
    """查一页文档；``fetch`` 是事务外的只读连接或事务的 ``fetch``。"""
    conditions = parse_where(where)
    order = parse_order_by(order_by)
    check_limit(limit)
    cursor = decode_cursor(order, after) if after is not None else None
    params = Params([owner_id, collection])
    base = " AND ".join(["owner_id = $1", "collection = $2",
                         *(condition_sql(cond, params) for cond in conditions)])
    kind: str | None = None
    if order.field is not None and order.field != "id":
        # 类型检查覆盖所有满足 where 的行，不只是当前页
        rows = await fetch(f"SELECT DISTINCT {type_expr(order.field)} AS t "  # noqa: S608
                           f"FROM {tables.documents} WHERE {base}", *params.values)
        kind = sort_kind(order.field, [r["t"] for r in rows], cursor)
    page = Params(params.values)
    if cursor is not None:
        base += " AND " + cursor_sql(order, cursor, kind, page)
    limit_at = page.add(limit + 1)
    rows = await fetch(
        f"SELECT {_DOC_COLUMNS} FROM {tables.documents} WHERE {base} "  # noqa: S608
        f"ORDER BY {order_sql(order, kind)} LIMIT {limit_at}", *page.values)
    docs = [_document(r) for r in rows]
    next_after = None
    if len(docs) > limit:
        last = docs[limit - 1]
        value = (last.id if order.field == "id"
                 else last.body.get(order.field) if order.field is not None else None)
        next_after = encode_cursor(order, value, last.id)
    return Page(docs[:limit], next_after)


class PostgresReadOnlyDocuments:
    """``Storage.documents``：每次取一条连接读已提交的数据；写一律拒绝。"""

    def __init__(self, db: PgDb) -> None:
        """引用连接池。"""
        self._db = db

    async def get(self, scope: Scope, collection: str, id: str) -> Document | None:
        """按 id 读一条已提交的文档。"""
        async with self._db.read(scope.owner_id) as conn:
            return await get_document(conn.fetch, self._db.tables, scope.owner_id, collection,
                                      id)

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
        """查已提交的文档（类型检查与取页同一个快照）。"""
        async with self._db.read(scope.owner_id) as conn:
            return await run_query(conn.fetch, self._db.tables, scope.owner_id, collection,
                                   where, order_by, limit, after)


_PendingEvent = tuple[str, dict[str, Any], Label, str | None, str | None]


class PostgresUnitOfWork:
    """Postgres 事务：进入时取连接、开事务、声明主人，退出时写事件、分配 seq 并提交。"""

    def __init__(self, db: PgDb, scope: Scope, now: Callable[[], datetime],
                 notify: Callable[[OwnerId, int], None]) -> None:
        """记录连接池、作用域、时钟与提交通知。"""
        self._db = db
        self.scope = scope
        self._now = now
        self._notify = notify
        self._phase: Literal["new", "open", "closed"] = "new"
        self._tx: PgTx | None = None
        self._pending: list[_PendingEvent] = []
        self.documents: DocumentStore = _TxDocuments(self)
        self.events: EventAppender = _TxEvents(self)

    @property
    def tx(self) -> PgTx:
        """本事务（进入之后才有）。"""
        if self._tx is None:
            raise RuntimeError("事务还没开始：只能在 async with storage.unit_of_work(...) 里用")
        return self._tx

    @property
    def tables(self) -> Tables:
        """核心表名。"""
        return self._db.tables

    def now(self) -> datetime:
        """当前时间。"""
        return self._now()

    def check(self, scope: Scope | None) -> None:
        """事务必须在进行中；给了作用域时必须是同一位主人。"""
        if self._phase != "open":
            raise RuntimeError("事务不在进行中：只能在 async with storage.unit_of_work(...) 里用")
        if scope is not None and scope.owner_id != self.scope.owner_id:
            raise ValueError("作用域与事务的主人不符：事务开给谁，就只能写谁的数据")

    async def __aenter__(self) -> PostgresUnitOfWork:
        """取连接、开事务；一个事务对象只能进一次，同一上下文不能嵌套。"""
        if self._phase != "new":
            raise RuntimeError("同一个事务对象不能重复进入")
        if self._db.current_tx() is not None:
            raise RuntimeError("不支持嵌套事务：这个上下文已经开着一个 unit_of_work")
        self._tx = await self._db.open_tx(self.scope.owner_id)
        self._db.active.set(self._tx)
        self._phase = "open"
        return self

    async def __aexit__(self, *exc: object) -> None:
        """无异常提交，有异常回滚；不论怎样都把连接还回池里。"""
        commit = not (exc and exc[0] is not None)
        self._phase = "closed"
        tx = self.tx
        max_seq: int | None = None
        committed = cancelled = False
        try:
            max_seq, cancelled = await self._db.close_tx(
                tx, commit, self._write_events if commit else None)
            committed = commit
        finally:
            if committed and max_seq is not None:
                self._notify(self.scope.owner_id, max_seq)  # 先通知，再做可能被取消的善后
            await tx.finish(committed)
        if cancelled:
            raise asyncio.CancelledError

    async def _write_events(self, conn: Any) -> int | None:
        """给登记的事件按主人分配连续 seq 并落库，返回最大 seq；没有事件返回 None。

        在事务的语句锁下、``COMMIT`` 之前直接用连接执行。
        """
        if not self._pending:
            return None
        owner_id, actor, at = self.scope.owner_id, self.scope.actor, self._now()
        count = len(self._pending)
        last = int(await conn.fetchval(
            f"INSERT INTO {self.tables.event_seq} AS s (owner_id, last_seq) "  # noqa: S608
            "VALUES ($1, $2) ON CONFLICT (owner_id) "
            "DO UPDATE SET last_seq = s.last_seq + EXCLUDED.last_seq RETURNING s.last_seq",
            owner_id, count))
        first = last - count + 1
        rows = [(owner_id, first + n, str(ULID()), type, actor.kind, actor.id, dump_label(label),
                 at, commission_id, causation_id, dump_json(payload))
                for n, (type, payload, label, commission_id, causation_id)
                in enumerate(self._pending)]
        await conn.executemany(
            f"INSERT INTO {self.tables.events} (owner_id, seq, event_id, type, "  # noqa: S608
            "actor_kind, actor_id, label, at, commission_id, causation_id, payload) "
            "VALUES ($1, $2, $3, $4, $5, $6, $7::jsonb, $8, $9, $10, $11::jsonb)", rows)
        return last

    def add_event(self, type: str, payload: Mapping[str, Any], label: Label,
                  commission_id: str | None, causation_id: str | None) -> None:
        """登记一条事件；名字不合规、没登记、payload 不合模型都在这里抛错（事务随之回滚）。

        落下的是模型的 JSON 形状，立刻按 JSON 往返取副本。
        """
        self.check(None)
        copied = json.loads(dump_json(validate_payload(type, payload)))
        check_params([commission_id, causation_id])
        self._pending.append((type, copied, label, commission_id, causation_id))


class _TxEvents:
    """事务里的事件登记。"""

    def __init__(self, uow: PostgresUnitOfWork) -> None:
        """引用所属事务。"""
        self._uow = uow

    def append(self, type: str, payload: Mapping[str, Any], *, label: Label,
               commission_id: str | None = None, causation_id: str | None = None) -> None:
        """登记一条事件。"""
        self._uow.add_event(type, payload, label, commission_id, causation_id)


class _TxDocuments:
    """事务里的文档存储：经事务的连接读写，读得到本事务没提交的改动。"""

    def __init__(self, uow: PostgresUnitOfWork) -> None:
        """引用所属事务。"""
        self._uow = uow

    async def get(self, scope: Scope, collection: str, id: str) -> Document | None:
        """按 id 读。"""
        self._uow.check(scope)
        return await get_document(self._uow.tx.fetch, self._uow.tables, scope.owner_id,
                                  collection, id)

    async def put(self, scope: Scope, collection: str, id: str, body: dict[str, Any], *,
                  label: Label, expected_version: int | None) -> Document:
        """新建或改写；版本校验就在写语句的 ``WHERE`` 里。"""
        self._uow.check(scope)
        text, at, docs = dump_json(body), self._uow.now(), self._uow.tables.documents
        key = (scope.owner_id, collection, id)
        if expected_version is None:
            version = await self._uow.tx.fetchval(
                f"INSERT INTO {docs} (owner_id, collection, id, version, body, label, "  # noqa: S608
                "updated_at) VALUES ($1, $2, $3, 1, $4::jsonb, $5::jsonb, $6) "
                "ON CONFLICT (owner_id, collection, id) DO NOTHING RETURNING version",
                *key, text, dump_label(label), at)
            if version is None:
                raise VersionConflict(f"文档 {collection}/{id} 已存在")
        else:
            version = await self._uow.tx.fetchval(
                f"UPDATE {docs} SET version = version + 1, body = $4::jsonb, "  # noqa: S608
                "label = $5::jsonb, updated_at = $6 "
                "WHERE owner_id = $1 AND collection = $2 AND id = $3 AND version = $7 "
                "RETURNING version", *key, text, dump_label(label), at, expected_version)
            if version is None:
                await self._missing_or_stale(scope, collection, id, expected_version)
        return Document(collection, id, int(version), json.loads(text), label, at)

    async def delete(self, scope: Scope, collection: str, id: str, *,
                     expected_version: int) -> None:
        """真删；版本不符抛 ``VersionConflict``，不存在抛 ``NotFound``。"""
        self._uow.check(scope)
        deleted = await self._uow.tx.fetchval(
            f"DELETE FROM {self._uow.tables.documents} "  # noqa: S608
            "WHERE owner_id = $1 AND collection = $2 AND id = $3 AND version = $4 "
            "RETURNING version", scope.owner_id, collection, id, expected_version)
        if deleted is None:
            await self._missing_or_stale(scope, collection, id, expected_version)

    async def _missing_or_stale(self, scope: Scope, collection: str, id: str,
                                expected_version: int) -> None:
        """带版本的写影响了 0 行：查清是不存在（``NotFound``）还是版本不符（``VersionConflict``）。"""
        current = await self._uow.tx.fetchval(
            f"SELECT version FROM {self._uow.tables.documents} "  # noqa: S608
            "WHERE owner_id = $1 AND collection = $2 AND id = $3",
            scope.owner_id, collection, id)
        if current is None:
            raise NotFound(f"文档 {collection}/{id} 不存在")
        raise VersionConflict(f"文档 {collection}/{id} 版本是 {current}，不是 {expected_version}")

    async def query(self, scope: Scope, collection: str, *,
                    where: Mapping[str, Any] | None = None, order_by: str | None = None,
                    limit: int = 100, after: str | None = None) -> Page[Document]:
        """查询，看得到本事务没提交的改动。"""
        self._uow.check(scope)
        return await run_query(self._uow.tx.fetch, self._uow.tables, scope.owner_id,
                               collection, where, order_by, limit, after)


async def read_events(fetch: Fetch, tables: Tables, scope: Scope, *, after_seq: int,
                      limit: int, types: Collection[str] | None) -> list[EventEnvelope]:
    """读某主人 ``after_seq`` 之后的事件，按 seq 升序；``types`` 先经 ``check_types`` 校验。"""
    check_limit(limit)
    wanted = check_types(types)
    params = Params([scope.owner_id, after_seq])
    sql = (f"SELECT seq, event_id, type, actor_kind, actor_id, label::text AS label, at, "  # noqa: S608
           f"commission_id, causation_id, payload::text AS payload FROM {tables.events} "
           "WHERE owner_id = $1 AND seq > $2")
    if wanted is not None:
        sql += f" AND type = ANY({params.add(list(wanted))}::text[])"
    sql += f" ORDER BY seq LIMIT {params.add(limit)}"
    return [EventEnvelope(r["event_id"], scope.owner_id, r["seq"], r["type"],
                          Actor(r["actor_kind"], r["actor_id"]), load_label(r["label"]), r["at"],
                          r["commission_id"], r["causation_id"], json.loads(r["payload"]))
            for r in await fetch(sql, *params.values)]
