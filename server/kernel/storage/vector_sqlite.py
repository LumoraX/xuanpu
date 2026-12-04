"""向量索引的 SQLite 实现（契约稿第 8.3 节，迁移集合 ``memory_vector``）。

写走 ``SqliteDb.write()``：当前上下文已开着 ``unit_of_work`` 的事务就跟着它提交或回滚（与
``SqliteTextIndex`` 同一做法），所以忘掉一条断言时删向量与删断言同提交。检索走只读连接，只看已提交的。
"""

from __future__ import annotations

import json
import time
from typing import TYPE_CHECKING

from server.kernel.errors import QuotaExceededError
from server.kernel.storage.vector import DEFAULT_MAX_ROWS
from server.kernel.storage.vector_cache import MatrixCache, decode, encode, rank

if TYPE_CHECKING:
    from server.kernel.models.ports import Vector
    from server.kernel.scope import Label, Scope
    from server.kernel.storage.sqlite import SqliteStorage
    from server.kernel.storage.sqlite.connection import SqliteDb
    from server.kernel.storage.vector import VectorHit

__all__ = ["SqliteVectorIndex", "label_json"]


def label_json(label: Label) -> str:
    """标签存成 JSON 串。"""
    return json.dumps({"compartment": label.compartment.kind,
                       "realm_id": label.compartment.realm_id, "trust": label.trust,
                       "sensitivity": label.sensitivity}, ensure_ascii=False)


def _check(label: Label, vector: Vector) -> None:
    """外来标签与空向量拒收。"""
    if label.trust == "external":
        raise ValueError("语义索引不收 trust=external 的内容")
    if not vector:
        raise ValueError("向量不能是空的")


class SqliteVectorIndex:
    """``VectorIndex`` 的 SQLite 实现，另交 ``index_entries``、``erase``（注销用）。"""

    def __init__(self, db: SqliteDb, *, max_rows: int = DEFAULT_MAX_ROWS,
                 cache: MatrixCache | None = None) -> None:
        """引用连接；每位主人每个命名空间至多 ``max_rows`` 条。"""
        if max_rows < 1:
            raise ValueError("max_rows 要是正数")
        self._db = db
        self._max = max_rows
        self._cache = cache or MatrixCache()

    @classmethod
    def of(cls, storage: SqliteStorage, **kw: object) -> SqliteVectorIndex:
        """用核心存储的连接造：向量的写要进同一个事务，存储没另交出连接。"""
        return cls(storage._db, **kw)  # type: ignore[arg-type]  # noqa: SLF001

    async def upsert(self, scope: Scope, namespace: str, id: str, vector: Vector, *,  # noqa: A002
                     model: str, label: Label) -> None:
        """存一条；外来、维数不符拒收；新 id 超额抛 ``QuotaExceededError``。"""
        _check(label, vector)
        self._db.check_owner(scope.owner_id)
        async with self._db.write() as tx:
            cur = await tx.execute(
                "SELECT dims FROM xp_vectors WHERE owner_id = ? LIMIT 1", (scope.owner_id,))
            row = await cur.fetchone()
            if row is not None and int(row[0]) != len(vector):
                raise ValueError(f"向量维数 {len(vector)} 与已存的 {row[0]} 维不一致")
            cur = await tx.execute(
                "SELECT (SELECT count(*) FROM xp_vectors WHERE owner_id = ? AND namespace = ?), "
                "EXISTS (SELECT 1 FROM xp_vectors WHERE owner_id = ? AND namespace = ? "
                "AND id = ?)", (scope.owner_id, namespace, scope.owner_id, namespace, id))
            count, exists = await cur.fetchone()  # type: ignore[misc]
            if not exists and int(count) >= self._max:
                raise QuotaExceededError(f"命名空间 {namespace} 的向量已到上限 {self._max} 条")
            await tx.execute(
                "INSERT INTO xp_vectors (owner_id, namespace, id, model, dims, vector, label, "
                "updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (owner_id, namespace, id) DO UPDATE SET model = excluded.model, "
                "dims = excluded.dims, vector = excluded.vector, label = excluded.label, "
                "updated_at = excluded.updated_at",
                (scope.owner_id, namespace, id, model, len(vector), encode(vector),
                 label_json(label), time.time_ns() // 1000))

    async def delete(self, scope: Scope, namespace: str, id: str) -> None:  # noqa: A002
        """删一条；没有就什么也不做。"""
        self._db.check_owner(scope.owner_id)
        async with self._db.write() as tx:
            await tx.execute(
                "DELETE FROM xp_vectors WHERE owner_id = ? AND namespace = ? AND id = ?",
                (scope.owner_id, namespace, id))

    async def search(self, scope: Scope, namespace: str, vector: Vector, *,
                     model: str, limit: int = 20) -> list[VectorHit]:
        """同一模型里按余弦从大到小，至多 ``limit`` 条；同分按 id 升序。"""
        if limit < 1:
            raise ValueError("limit 要是正数")
        reader = self._db.reader
        cur = await reader.execute(
            "SELECT count(*), max(updated_at), max(dims) FROM xp_vectors "
            "WHERE owner_id = ? AND namespace = ? AND model = ?",
            (scope.owner_id, namespace, model))
        count, latest, dims = await cur.fetchone()  # type: ignore[misc]
        stored = await self._reader_dims(scope)
        if not vector or (stored is not None and stored != len(vector)):
            raise ValueError(f"查询向量维数 {len(vector)} 与已存的 {stored} 维不一致")
        if not count:
            return []
        key = (scope.owner_id, namespace, model)
        entry = self._cache.get(key, (int(count), latest))
        if entry is None:
            cur = await reader.execute(
                "SELECT id, vector, dims FROM xp_vectors WHERE owner_id = ? AND namespace = ? "
                "AND model = ? ORDER BY id", (scope.owner_id, namespace, model))
            rows = list(await cur.fetchall())
            entry = self._cache.put(key, (int(count), latest), [r[0] for r in rows],
                                    [decode(r[1], int(r[2])) for r in rows], int(dims))
        return rank(entry, vector, limit)

    async def _reader_dims(self, scope: Scope) -> int | None:
        """只读连接上这位主人已存向量的维数。"""
        cur = await self._db.reader.execute(
            "SELECT dims FROM xp_vectors WHERE owner_id = ? LIMIT 1", (scope.owner_id,))
        row = await cur.fetchone()
        return None if row is None else int(row[0])

    async def count(self, scope: Scope, namespace: str) -> int:
        """这个命名空间里有几条（已提交的）。"""
        cur = await self._db.reader.execute(
            "SELECT count(*) FROM xp_vectors WHERE owner_id = ? AND namespace = ?",
            (scope.owner_id, namespace))
        row = await cur.fetchone()
        return 0 if row is None else int(row[0])

    async def index_entries(self, scope: Scope) -> list[tuple[str, str]]:
        """这位主人存的全部（命名空间，id），升序。"""
        cur = await self._db.reader.execute(
            "SELECT namespace, id FROM xp_vectors WHERE owner_id = ? ORDER BY namespace, id",
            (scope.owner_id,))
        return [(r[0], r[1]) for r in await cur.fetchall()]

    async def erase(self, scope: Scope) -> None:
        """删掉这位主人的全部向量与缓存；库里还没有向量表（从没开过语义索引）就没什么可删。"""
        self._db.check_owner(scope.owner_id)
        cur = await self._db.reader.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'xp_vectors'")
        if await cur.fetchone() is None:
            self._cache.drop_owner(scope.owner_id)
            return
        async with self._db.write() as tx:
            await tx.execute("DELETE FROM xp_vectors WHERE owner_id = ?", (scope.owner_id,))
        self._cache.drop_owner(scope.owner_id)
