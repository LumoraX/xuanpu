"""SQLite 的全文检索：FTS5 trigram 分词，不足三个字的词退到 ``LIKE``。

trigram 对中文不需要分词、中英混排也能搜，代价是少于三个字符的词建不出索引项，所以这样的词
（如两个字的人名）改用对 ``text`` 列的 ``LIKE``（转义 ``%``、``_``）。每个词都要命中；只搜
正文 ``text``，不搜 ``fields``；不分大小写（``LIKE`` 只折叠 ASCII 大小写）。
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from server.kernel.storage.ports import Hit
from server.kernel.storage.query import check_limit

if TYPE_CHECKING:
    from collections.abc import Mapping

    from server.kernel.scope import Scope
    from server.kernel.storage.sqlite.connection import SqliteDb

_TRIGRAM_MIN = 3


def _like_pattern(term: str) -> str:
    """把词转成 ``LIKE '%词%' ESCAPE '\\'`` 的模式，词里的 ``%``、``_``、``\\`` 按字面。"""
    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _fts_phrase(term: str) -> str:
    """把词包成 FTS5 的短语（双引号内的引号要双写），避免被当成查询语法。"""
    return '"' + term.replace('"', '""') + '"'


class SqliteTextIndex:
    """``Storage.index``：写走写连接（取写锁），搜走只读连接。"""

    def __init__(self, db: SqliteDb) -> None:
        """引用连接。"""
        self._db = db

    async def upsert(self, scope: Scope, namespace: str, id: str, text: str, *,
                     fields: Mapping[str, str]) -> None:
        """建或替换一条索引。"""
        payload = json.dumps(dict(fields), ensure_ascii=False)
        self._db.check_owner(scope.owner_id)
        async with self._db.write() as tx:
            await tx.execute(
                "INSERT INTO xp_text_docs (owner_id, namespace, id, text, fields) "
                "VALUES (?, ?, ?, ?, ?) ON CONFLICT (owner_id, namespace, id) "
                "DO UPDATE SET text = excluded.text, fields = excluded.fields",
                (scope.owner_id, namespace, id, text, payload))

    async def search(self, scope: Scope, namespace: str, query: str, *,
                     limit: int = 20) -> list[Hit]:
        """检索，按相关度从高到低，同分按 id 正序；空查询抛 ``ValueError``。"""
        check_limit(limit)
        terms = query.split()
        if not terms:
            raise ValueError("检索词不能为空")
        long_terms = [t for t in terms if len(t) >= _TRIGRAM_MIN]
        short_terms = [t for t in terms if len(t) < _TRIGRAM_MIN]
        where = "d.owner_id = ? AND d.namespace = ?"
        params: list[object] = [scope.owner_id, namespace]
        if long_terms:
            score = "-bm25(xp_text_index)"
            source = "xp_text_index JOIN xp_text_docs d ON d.rowid = xp_text_index.rowid"
            where += " AND xp_text_index MATCH ?"
            params.append(" AND ".join(_fts_phrase(t) for t in long_terms))
        else:
            score = "1.0"
            source = "xp_text_docs d"
        for term in short_terms:
            where += " AND d.text LIKE ? ESCAPE '\\'"
            params.append(_like_pattern(term))
        cur = await self._db.reader.execute(
            f"SELECT d.id, {score} AS score, d.fields FROM {source} "  # noqa: S608
            f"WHERE {where} ORDER BY score DESC, d.id LIMIT ?", [*params, limit])
        return [Hit(r[0], float(r[1]), json.loads(r[2])) for r in await cur.fetchall()]

    async def remove(self, scope: Scope, namespace: str, id: str) -> None:
        """删一条索引；不存在是空操作。"""
        self._db.check_owner(scope.owner_id)
        async with self._db.write() as tx:
            await tx.execute(
                "DELETE FROM xp_text_docs WHERE owner_id = ? AND namespace = ? AND id = ?",
                (scope.owner_id, namespace, id))
