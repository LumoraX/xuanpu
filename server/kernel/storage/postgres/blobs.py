"""Postgres 实现配套的二进制对象存储：元数据在库里（真相），字节在可插拔的对象存储里。

字节放在 ``ObjectStore``（``server.kernel.storage.objectstore``：本机目录 ``LocalObjectStore``，
或 S3 兼容的 ``S3ObjectStore``），对象键是 ``<owner_id>/<ULID>``——本机目录下就是与 SQLite 版相同的
平铺 ``<根目录>/<owner_id>/<ULID>`` 文件。每次 ``put`` 写一个全新的对象，元数据行
``blobs(owner_id, key, file, ...)`` 指向它；读以元数据为准：没有行就是 ``NotFound``，
即使对象存储里有东西。事务里（含事务派生的子任务）的 ``put`` / ``delete`` 属于该事务（约定 14）：

- ``put``：新对象先写好再改元数据，所以已提交的行永远指向存在的对象；提交后删掉被取代的旧对象，
  回滚时删掉新对象；
- ``delete``：只删元数据行，提交后才删对象，回滚则对象与行都原样。

改元数据的语句一旦可能入队，对象的去留就只由「语句是否执行成功」与「事务提交还是回滚」决定
（``enqueue_with_cleanup``），调用方被取消或吞掉取消都不提前删对象。

崩溃窗口：库已提交、旧对象还没删（或回滚前新对象还没删）时进程退出，会留下无人引用的孤儿对象，
只占空间，不影响读写。``key`` 来自调用方，只存在库里、不进对象键，但仍按对象存储的键规则校验
（纵深防御，与 SQLite 版一致）；主人 id 要当对象键的一段，不能含 ``/``。

给 ``PostgresStorage`` 的对象存储应当专用（或至少不与别的用途共用 ``<owner_id>/`` 这一层）。
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from ulid import ULID

from server.kernel.storage.objectstore.base import ObjectNotFoundError, validate_key
from server.kernel.storage.ports import BlobRef, NotFound
from server.kernel.storage.postgres.connection import settle
from server.kernel.storage.postgres.documents import dump_label
from server.kernel.storage.postgres.sql import check_params

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Sequence

    from server.kernel.scope import Label, Scope
    from server.kernel.storage.objectstore.base import ObjectStore
    from server.kernel.storage.postgres.connection import PgDb, PgTx

    Action = Callable[[], Awaitable[None]]

logger = logging.getLogger(__name__)

_READ_RETRIES = 3


def check_key(owner_id: str, key: str) -> None:
    """主人 id 要能当对象键的一段，key 要符合对象键规则；不合就抛 ``ValueError``。"""
    if "/" in owner_id:
        raise ValueError(f"主人 id {owner_id!r} 不能用作对象键的一段")
    validate_key(owner_id)
    validate_key(key)


def object_key(owner_id: str, name: str) -> str:
    """某主人某个对象在对象存储里的键。"""
    return f"{owner_id}/{name}"


def enqueue_with_cleanup(tx: PgTx, sql: str, args: Sequence[Any], *,
                         if_applied: Action | None, if_dropped: Action | None,
                         ) -> asyncio.Task[Any]:
    """把一条改对象元数据的语句交给事务执行，对象善后交给「语句结局 + 事务结局」决定。

    先校验（事务开着、参数可用），再同步登记提交后、回滚后两个动作，再把语句入队，中间没有
    ``await``。之后不论调用方是否被取消、是否吞掉了取消，语句执行成功且事务提交才跑
    ``if_applied``，其余情况（语句失败、事务回滚）跑 ``if_dropped``；调用方不得再自行删对象。
    事务已结束时直接抛 ``RuntimeError``，什么都没登记、语句也不入队。返回语句的任务。
    """
    tx.check_open()
    check_params(args)
    stmt: list[asyncio.Task[Any]] = []

    async def applied() -> bool:
        """等语句落定，返回它是否执行成功。"""
        await asyncio.gather(stmt[0], return_exceptions=True)
        return not stmt[0].cancelled() and stmt[0].exception() is None

    async def after_commit() -> None:
        """提交后：语句成功则 ``if_applied``，否则 ``if_dropped``。"""
        action = if_applied if await applied() else if_dropped
        if action is not None:
            await action()

    async def after_rollback() -> None:
        """回滚后：语句不论成败都作废，跑 ``if_dropped``。"""
        await applied()
        if if_dropped is not None:
            await if_dropped()

    tx.add_commit(after_commit)
    tx.add_rollback(after_rollback)
    stmt.append(tx.submit("execute", sql, *args))
    return stmt[0]


class PostgresBlobs:
    """``Storage.blobs``。"""

    def __init__(self, db: PgDb, objects: ObjectStore) -> None:
        """记下连接池与存字节的对象存储。"""
        self._db = db
        self._objects = objects

    def _remover(self, owner_id: str, name: str) -> Action:
        """造一个「删这个对象」的善后动作（对象已不在也行）。"""
        key = object_key(owner_id, name)

        async def remove() -> None:
            """删对象。"""
            await self._objects.delete(key)

        return remove

    async def put(self, scope: Scope, key: str, data: bytes, *, content_type: str,
                  label: Label) -> BlobRef:
        """存一个对象；同一主人同名覆盖。属于当前事务时随事务提交或回滚。"""
        owner = scope.owner_id
        check_key(owner, key)
        check_params([content_type])
        self._db.check_owner(owner)
        name = str(ULID())
        await self._objects.put(object_key(owner, name), bytes(data), content_type=content_type)
        discard_new = self._remover(owner, name)
        registered = False
        try:
            async with self._db.write(owner) as tx:
                old = await tx.fetchval(
                    f"SELECT file FROM {self._db.tables.blobs} "  # noqa: S608
                    "WHERE owner_id = $1 AND key = $2", owner, key)
                stmt = enqueue_with_cleanup(
                    tx,
                    f"INSERT INTO {self._db.tables.blobs} "  # noqa: S608
                    "(owner_id, key, file, size, content_type, label) "
                    "VALUES ($1, $2, $3, $4, $5, $6::jsonb) ON CONFLICT (owner_id, key) "
                    "DO UPDATE SET file = EXCLUDED.file, size = EXCLUDED.size, "
                    "content_type = EXCLUDED.content_type, label = EXCLUDED.label",
                    (owner, key, name, len(data), content_type, dump_label(label)),
                    if_applied=self._remover(owner, old) if old is not None else None,
                    if_dropped=discard_new)
                registered = True  # 从此新对象的去留只由语句与事务的结局决定，这里不再动它
                await settle(stmt)
        except BaseException:
            if not registered:  # 善后没登记上（事务没开成、已结束或查旧行失败）：新对象无人引用
                await asyncio.shield(discard_new())
            raise
        return BlobRef(key, len(data), content_type)

    async def get(self, scope: Scope, ref: BlobRef) -> bytes:
        """读一个对象（以元数据为准）；没有元数据行抛 NotFound。

        当前上下文有同一位主人的事务时经它读（看得到本事务没提交的改动），否则读已提交的。
        """
        owner = scope.owner_id
        check_key(owner, ref.key)
        tx = self._db.current_tx()
        if tx is not None and tx.owner_id != owner:
            tx = None
        sql = f"SELECT file FROM {self._db.tables.blobs} WHERE owner_id = $1 AND key = $2"  # noqa: S608
        for _ in range(_READ_RETRIES):
            if tx is not None:
                name = await tx.fetchval(sql, owner, ref.key)
            else:
                async with self._db.read(owner) as conn:
                    name = await conn.fetchval(sql, owner, ref.key)
            if name is None:
                raise NotFound(f"对象 {ref.key} 不存在")
            try:
                return await self._objects.get(object_key(owner, name))
            except ObjectNotFoundError:
                continue  # 读行与读对象之间被并发覆盖并删掉旧对象：重读一次行
        logger.error("对象 %s 的元数据指向的对象不存在（主人 %s）", ref.key, owner)
        raise NotFound(f"对象 {ref.key} 的内容丢失")

    async def delete(self, scope: Scope, ref: BlobRef) -> None:
        """删一个对象；不存在抛 NotFound。对象在提交后才删，回滚则原样保留。"""
        owner = scope.owner_id
        check_key(owner, ref.key)
        self._db.check_owner(owner)
        async with self._db.write(owner) as tx:
            name = await tx.fetchval(
                f"SELECT file FROM {self._db.tables.blobs} "  # noqa: S608
                "WHERE owner_id = $1 AND key = $2", owner, ref.key)
            if name is None:
                raise NotFound(f"对象 {ref.key} 不存在")
            stmt = enqueue_with_cleanup(
                tx, f"DELETE FROM {self._db.tables.blobs} "  # noqa: S608
                "WHERE owner_id = $1 AND key = $2", (owner, ref.key),
                if_applied=self._remover(owner, name), if_dropped=None)
            await settle(stmt)
