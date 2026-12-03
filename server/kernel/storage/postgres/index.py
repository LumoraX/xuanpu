"""Postgres 的全文检索：``pg_trgm``，每个词按 ``ILIKE '%词%'`` 命中，按三元组相似度排序。

不需要分词：中文、中英混排、两个字的人名都按子串命中（约定 9）。``text`` 列上有
``gin_trgm_ops`` 的 GIN 索引，三个字符及以上的词由索引加速；更短的词索引帮不上，退到逐行比较，
结果仍然正确。``ILIKE`` 按库的字符类型规则折叠大小写（不只 ASCII）。只搜正文 ``text``，
不搜 ``fields``；相关度是 ``similarity(text, 查询)``，同分按 id 正序。

写（``upsert`` / ``remove``）在 ``unit_of_work`` 里（含它派生的子任务）随事务提交或回滚，事务外
自带一个小事务（约定 14）；检索总是另取连接，只看已提交的。
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from server.kernel.storage.ports import Hit
from server.kernel.storage.postgres.sql import Params, dump_json, like_pattern
from server.kernel.storage.query import check_limit

if TYPE_CHECKING:
    from collections.abc import Mapping

    from server.kernel.scope import Scope
    from server.kernel.storage.postgres.connection import PgDb


class PostgresTextIndex:
    """``Storage.index``。"""

    def __init__(self, db: PgDb) -> None:
        """引用连接池。"""
        self._db = db

    async def upsert(self, scope: Scope, namespace: str, id: str, text: str, *,
                     fields: Mapping[str, str]) -> None:
        """建或替换一条索引。"""
        payload = dump_json(dict(fields))
        self._db.check_owner(scope.owner_id)
        async with self._db.write(scope.owner_id) as tx:
            await tx.execute(
                f"INSERT INTO {self._db.tables.text_docs} "  # noqa: S608
                "(owner_id, namespace, id, text, fields) VALUES ($1, $2, $3, $4, $5::jsonb) "
                "ON CONFLICT (owner_id, namespace, id) "
                "DO UPDATE SET text = EXCLUDED.text, fields = EXCLUDED.fields",
                scope.owner_id, namespace, id, text, payload)

    async def search(self, scope: Scope, namespace: str, query: str, *,
                     limit: int = 20) -> list[Hit]:
        """检索，按相关度从高到低，同分按 id 正序；空查询抛 ``ValueError``。"""
        check_limit(limit)
        terms = query.split()
        if not terms:
            raise ValueError("检索词不能为空")
        params = Params([scope.owner_id, namespace])
        where = "owner_id = $1 AND namespace = $2" + "".join(
            f" AND text ILIKE {params.add(like_pattern(term))} ESCAPE '\\'" for term in terms)
        score = f"similarity(text, {params.add(query)})::float8"
        sql = (f"SELECT id, {score} AS score, fields::text AS fields "  # noqa: S608
               f"FROM {self._db.tables.text_docs} WHERE {where} "
               f"ORDER BY score DESC, id LIMIT {params.add(limit)}")
        async with self._db.read(scope.owner_id) as conn:
            rows = await conn.fetch(sql, *params.values)
        return [Hit(r["id"], float(r["score"]), json.loads(r["fields"])) for r in rows]

    async def remove(self, scope: Scope, namespace: str, id: str) -> None:
        """删一条索引；不存在是空操作。"""
        self._db.check_owner(scope.owner_id)
        async with self._db.write(scope.owner_id) as tx:
            await tx.execute(
                f"DELETE FROM {self._db.tables.text_docs} "  # noqa: S608
                "WHERE owner_id = $1 AND namespace = $2 AND id = $3",
                scope.owner_id, namespace, id)
