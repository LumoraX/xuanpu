"""向量索引的 Postgres 实现（契约稿第 8.3 节，迁移集合 ``memory_vector``）。

表 ``xp_vectors`` 按 ``owner_id`` 开行级安全并 ``FORCE``；每条语句都在声明了主人的事务里跑。写走
``PgDb.write(owner)``：当前上下文开着 ``unit_of_work`` 的事务就跟着它提交或回滚，所以忘掉一条断言时
删向量与删断言同提交。检索另取只读连接，只看已提交的。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from server.kernel.errors import QuotaExceededError
from server.kernel.storage.vector import DEFAULT_MAX_ROWS
from server.kernel.storage.vector_cache import MatrixCache, decode, encode, rank
from server.kernel.storage.vector_sqlite import label_json

if TYPE_CHECKING:
    from taifeng_stores import SqlNamespace

    from server.kernel.models.ports import Vector
    from server.kernel.scope import Label, Scope
    from server.kernel.storage.postgres import PostgresStorage
    from server.kernel.storage.postgres.connection import PgDb
    from server.kernel.storage.vector import VectorHit

__all__ = ["PostgresVectorIndex"]


class PostgresVectorIndex:
    """``VectorIndex`` 的 Postgres 实现，另交 ``index_entries``、``erase``（注销用）。"""

    def __init__(self, db: PgDb, namespace: SqlNamespace, *, max_rows: int = DEFAULT_MAX_ROWS,
                 cache: MatrixCache | None = None) -> None:
        """引用连接池与核心表的命名空间；每位主人每个命名空间至多 ``max_rows`` 条。"""
        if max_rows < 1:
            raise ValueError("max_rows 要是正数")
        self._db = db
        self._table = namespace.table("vectors")
        self._max = max_rows
        self._cache = cache or MatrixCache()

    @classmethod
    def of(cls, storage: PostgresStorage, namespace: SqlNamespace,
           **kw: object) -> PostgresVectorIndex:
        """用核心存储的连接池造：向量的写要进同一个事务，存储没另交出连接。"""
        return cls(storage._db, namespace, **kw)  # type: ignore[arg-type]  # noqa: SLF001

    async def upsert(self, scope: Scope, namespace: str, id: str, vector: Vector, *,  # noqa: A002
                     model: str, label: Label) -> None:
        """存一条；外来、维数不符拒收；新 id 超额抛 ``QuotaExceededError``。"""
        if label.trust == "external":
            raise ValueError("语义索引不收 trust=external 的内容")
        if not vector:
            raise ValueError("向量不能是空的")
        t, owner = self._table, scope.owner_id
        self._db.check_owner(owner)
        async with self._db.write(owner) as tx:
            row = await tx.fetchrow(
                f"SELECT (SELECT dims FROM {t} WHERE owner_id = $1 LIMIT 1) AS d, "  # noqa: S608
                f"(SELECT count(*) FROM {t} WHERE owner_id = $1 AND namespace = $2) AS n, "
                f"EXISTS (SELECT 1 FROM {t} WHERE owner_id = $1 AND namespace = $2 AND id = $3) "
                "AS e", owner, namespace, id)
            if row["d"] is not None and int(row["d"]) != len(vector):
                raise ValueError(f"向量维数 {len(vector)} 与已存的 {row['d']} 维不一致")
            if not row["e"] and int(row["n"]) >= self._max:
                raise QuotaExceededError(f"命名空间 {namespace} 的向量已到上限 {self._max} 条")
            await tx.execute(
                f"INSERT INTO {t} (owner_id, namespace, id, model, dims, vector, label, "  # noqa: S608
                "updated_at) VALUES ($1, $2, $3, $4, $5, $6, $7::jsonb, clock_timestamp()) "
                "ON CONFLICT (owner_id, namespace, id) DO UPDATE SET model = EXCLUDED.model, "
                "dims = EXCLUDED.dims, vector = EXCLUDED.vector, label = EXCLUDED.label, "
                "updated_at = EXCLUDED.updated_at",
                owner, namespace, id, model, len(vector), encode(vector), label_json(label))

    async def delete(self, scope: Scope, namespace: str, id: str) -> None:  # noqa: A002
        """删一条；没有就什么也不做。"""
        self._db.check_owner(scope.owner_id)
        async with self._db.write(scope.owner_id) as tx:
            await tx.execute(
                f"DELETE FROM {self._table} WHERE owner_id = $1 AND namespace = $2 AND id = $3",  # noqa: S608
                scope.owner_id, namespace, id)

    async def search(self, scope: Scope, namespace: str, vector: Vector, *,
                     model: str, limit: int = 20) -> list[VectorHit]:
        """同一模型里按余弦从大到小，至多 ``limit`` 条；同分按 id 升序。"""
        if limit < 1:
            raise ValueError("limit 要是正数")
        t, owner = self._table, scope.owner_id
        async with self._db.read(owner) as conn:
            stored = await conn.fetchval(f"SELECT dims FROM {t} WHERE owner_id = $1 LIMIT 1",  # noqa: S608
                                         owner)
            if not vector or (stored is not None and int(stored) != len(vector)):
                raise ValueError(f"查询向量维数 {len(vector)} 与已存的 {stored} 维不一致")
            stat = await conn.fetchrow(
                f"SELECT count(*) AS n, max(updated_at) AS u, max(dims) AS d FROM {t} "  # noqa: S608
                "WHERE owner_id = $1 AND namespace = $2 AND model = $3", owner, namespace, model)
            if not stat["n"]:
                return []
            key = (owner, namespace, model)
            stamp = (int(stat["n"]), stat["u"])
            entry = self._cache.get(key, stamp)
            if entry is None:
                rows = await conn.fetch(
                    f"SELECT id, vector, dims FROM {t} WHERE owner_id = $1 AND namespace = $2 "  # noqa: S608
                    'AND model = $3 ORDER BY id COLLATE "C"', owner, namespace, model)
                entry = self._cache.put(key, stamp, [r["id"] for r in rows],
                                        [decode(r["vector"], int(r["dims"])) for r in rows],
                                        int(stat["d"]))
        return rank(entry, vector, limit)

    async def count(self, scope: Scope, namespace: str) -> int:
        """这个命名空间里有几条（已提交的）。"""
        async with self._db.read(scope.owner_id) as conn:
            n = await conn.fetchval(
                f"SELECT count(*) FROM {self._table} WHERE owner_id = $1 AND namespace = $2",  # noqa: S608
                scope.owner_id, namespace)
        return int(n)

    async def index_entries(self, scope: Scope) -> list[tuple[str, str]]:
        """这位主人存的全部（命名空间，id），升序。"""
        async with self._db.read(scope.owner_id) as conn:
            rows = await conn.fetch(
                f"SELECT namespace, id FROM {self._table} WHERE owner_id = $1 "  # noqa: S608
                "ORDER BY namespace, id", scope.owner_id)
        return [(r[0], r[1]) for r in rows]

    async def erase(self, scope: Scope) -> None:
        """删掉这位主人的全部向量与缓存；库里还没有向量表（没跑过 ``memory_vector`` 迁移）就没什么可删。"""
        self._db.check_owner(scope.owner_id)
        async with self._db.read(scope.owner_id) as conn:
            exists = await conn.fetchval("SELECT to_regclass($1) IS NOT NULL", self._table)
        if not exists:
            self._cache.drop_owner(scope.owner_id)
            return
        async with self._db.write(scope.owner_id) as tx:
            await tx.execute(f"DELETE FROM {self._table} WHERE owner_id = $1",  # noqa: S608
                             scope.owner_id)
        self._cache.drop_owner(scope.owner_id)
