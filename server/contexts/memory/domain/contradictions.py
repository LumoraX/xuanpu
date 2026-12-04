"""矛盾判定（N5 设计稿 5.4），纯函数。

同主语、同单值谓词的在用断言里：值规范化（NFKC、去空白与标点、大小写折叠）后相同、或一个包含另一个
且短的至少 2 个字、或都对得上同一个实体，算同一个值；有效期明确不重叠的两条不算冲突；还剩至少两种
互相冲突的值，就是一处矛盾。
"""

from __future__ import annotations

import hashlib
import unicodedata
from dataclasses import dataclass
from datetime import datetime  # noqa: TC003 —— dataclass 字段
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

__all__ = ["Conflict", "Member", "conflict", "norm_value", "overlaps", "same_value",
           "values_digest"]


def norm_value(value: str) -> str:
    """值的比较形：NFKC、去掉空白、标点与符号、大小写折叠。"""
    folded = unicodedata.normalize("NFKC", value).casefold()
    return "".join(ch for ch in folded if unicodedata.category(ch)[0] not in "PZSC")


@dataclass(frozen=True)
class Member:
    """参与判定的一条断言。

    Attributes:
        id: 断言 id。
        value: 原值（给人看）。
        valid_from / valid_to: 有效期，可空。
        entity_id: 值对得上的实体 id（值本身是实体 id、或等于某实体的名字或别名）；对不上为 None。
    """

    id: str
    value: str
    valid_from: datetime | None = None
    valid_to: datetime | None = None
    entity_id: str | None = None


@dataclass(frozen=True)
class Conflict:
    """一处矛盾：卷进来的断言 id（按给定顺序）与各种说法的代表值。"""

    assertion_ids: tuple[str, ...]
    values: tuple[str, ...]


def same_value(a: Member, b: Member) -> bool:
    """两条说的是不是同一个值。"""
    if a.entity_id is not None and a.entity_id == b.entity_id:
        return True
    x, y = norm_value(a.value), norm_value(b.value)
    if x == y:
        return True
    short, long_ = (x, y) if len(x) <= len(y) else (y, x)
    return len(short) >= 2 and short in long_


def _ts(dt: datetime | None, missing: float) -> float:
    """时间转时间戳；缺的一端当无限。"""
    return missing if dt is None else dt.timestamp()


def overlaps(a: Member, b: Member) -> bool:
    """有效期有没有可能重叠：任一条完全没给有效期算重叠；都给了（缺的一端当无限）且不交才不重叠。"""
    if (a.valid_from is None and a.valid_to is None) or (b.valid_from is None and b.valid_to is None):
        return True
    inf = float("inf")
    return (_ts(a.valid_from, -inf) <= _ts(b.valid_to, inf)
            and _ts(b.valid_from, -inf) <= _ts(a.valid_to, inf))


def _clusters(members: Sequence[Member]) -> list[int]:
    """按「同一个值」并查集分组，交回每条所在组的根下标。"""
    parent = list(range(len(members)))

    def root(i: int) -> int:
        """找根并压缩路径。"""
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(len(members)):
        for j in range(i + 1, len(members)):
            if same_value(members[i], members[j]):
                parent[root(j)] = root(i)
    return [root(i) for i in range(len(members))]


def conflict(members: Sequence[Member]) -> Conflict | None:
    """这一组里有没有矛盾：不同值的组之间至少有一对有效期重叠；有则交回卷进来的断言与代表值。"""
    roots = _clusters(members)
    involved: set[int] = set()
    for i in range(len(members)):
        for j in range(i + 1, len(members)):
            if roots[i] != roots[j] and overlaps(members[i], members[j]):
                involved.update((i, j))
    if not involved:
        return None
    ordered = sorted(involved)
    reps: dict[int, str] = {}
    for i in ordered:
        reps.setdefault(roots[i], members[i].value)
    return Conflict(assertion_ids=tuple(members[i].id for i in ordered),
                    values=tuple(reps.values()))


def values_digest(values: Sequence[str], aliases: Mapping[str, str] | None = None) -> str:
    """一组说法的指纹（主人裁决「都对」时记下；出现新值才重开）。"""
    keys = sorted({(aliases or {}).get(norm_value(v), norm_value(v)) for v in values})
    return hashlib.sha256("\x1f".join(keys).encode()).hexdigest()
