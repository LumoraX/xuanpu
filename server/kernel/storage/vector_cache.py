"""SQLite、Postgres 两份向量索引共用的部分：字节串编解码、进程内归一化矩阵缓存、余弦检索。

一位主人一个命名空间一个模型的全部向量读成一个归一化的 ``numpy`` float32 矩阵缓存在进程里，一次矩阵
乘法得余弦（N5 设计稿 5.5）。每次检索先问库里这一组的行数与最新更新时间，变了就重读，所以多进程部署
也不会读到旧的。缓存总量有上限（按字节），超了按最久未用淘汰。不用 ``sqlite-vec``、``pgvector`` 的理由见
W3-0 契约稿第 8.3 节（装扩展会挡住启动；一位主人万条以内精确计算是毫秒级）。
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import numpy as np

from server.kernel.storage.vector import VectorHit

if TYPE_CHECKING:
    from collections.abc import Sequence

    from server.kernel.models.ports import Vector

__all__ = ["DEFAULT_CACHE_BYTES", "MatrixCache", "Stamp", "decode", "encode", "rank"]

DEFAULT_CACHE_BYTES = 256 * 1024 * 1024
"""进程内矩阵缓存总量的缺省上限（256 MB）。"""

type Stamp = tuple[int, Any]
"""一组向量的版本：（行数，最新更新时间）。"""
type Key = tuple[str, str, str]
"""（主人，命名空间，模型）。"""


def encode(vector: Vector) -> bytes:
    """向量转 float32 小端字节串。"""
    return np.asarray(vector, dtype="<f4").tobytes()


def decode(blob: bytes, dims: int) -> np.ndarray[Any, np.dtype[np.float32]]:
    """字节串读回 float32 向量；长度对不上维数抛 ``ValueError``（存着的数据坏了）。"""
    arr = np.frombuffer(blob, dtype="<f4")
    if arr.shape[0] != dims:
        raise ValueError("存着的向量长度与维数不符")
    return arr.astype(np.float32)


@dataclass
class _Entry:
    """一组缓存：版本、id 与归一化矩阵。"""

    stamp: Stamp
    ids: list[str]
    matrix: np.ndarray[Any, np.dtype[np.float32]]


def _normalized(rows: Sequence[np.ndarray[Any, np.dtype[np.float32]]],
                dims: int) -> np.ndarray[Any, np.dtype[np.float32]]:
    """把行向量叠成矩阵并逐行归一化（零向量保持零，余弦算出来是 0）。"""
    if not rows:
        return np.zeros((0, dims), dtype=np.float32)
    m = np.vstack(rows).astype(np.float32)
    norms = np.linalg.norm(m, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return m / norms


class MatrixCache:
    """进程内的归一化矩阵缓存（按字节上限，最久未用淘汰）。"""

    def __init__(self, max_bytes: int = DEFAULT_CACHE_BYTES) -> None:
        """记下上限。"""
        if max_bytes < 1:
            raise ValueError("缓存上限要是正数")
        self._max = max_bytes
        self._entries: OrderedDict[Key, _Entry] = OrderedDict()

    def get(self, key: Key, stamp: Stamp) -> _Entry | None:
        """版本对得上就交回并记一次使用；否则 None。"""
        entry = self._entries.get(key)
        if entry is None or entry.stamp != stamp:
            return None
        self._entries.move_to_end(key)
        return entry

    def put(self, key: Key, stamp: Stamp, ids: list[str],
            rows: Sequence[np.ndarray[Any, np.dtype[np.float32]]], dims: int) -> _Entry:
        """放进一组并按上限淘汰最久未用的。"""
        entry = _Entry(stamp, ids, _normalized(rows, dims))
        self._entries[key] = entry
        self._entries.move_to_end(key)
        while sum(e.matrix.nbytes for e in self._entries.values()) > self._max \
                and len(self._entries) > 1:
            self._entries.popitem(last=False)
        return entry

    def drop_owner(self, owner_id: str) -> None:
        """丢掉一位主人的全部缓存（注销时）。"""
        for key in [k for k in self._entries if k[0] == owner_id]:
            del self._entries[key]


def rank(entry: _Entry, vector: Vector, limit: int) -> list[VectorHit]:
    """按余弦从大到小取前 ``limit`` 条；同分按 id 升序（缓存里的 id 须已升序）。"""
    if not entry.ids:
        return []
    q = np.asarray(vector, dtype=np.float32)
    norm = float(np.linalg.norm(q))
    scores = entry.matrix @ (q / norm) if norm else np.zeros(len(entry.ids), dtype=np.float32)
    # 行按 id 升序读进来：稳定排序下同分的仍按 id 升序
    order = np.argsort(-scores, kind="stable")[:limit]
    return [VectorHit(entry.ids[int(i)], float(scores[int(i)])) for i in order]
