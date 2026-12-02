"""持久分发器的游标文档：编码、解码与落库（只给 ``server.kernel.events.dispatcher`` 用）。

每个（主人, 处理器名）一份游标文档 ``events.cursor/<处理器名>``，是主人自己的文档，由分发器
用系统作用域在事务里带期望版本写。文档体::

    {handler, positions: {事件类型: seq}, last_seq, attempts, next_attempt_at, error_code}

- ``positions``：每种登记类型处理到的 seq；读日志的起点是该处理器当前登记类型位置的最小值
  （没有的类型算 0），这样老处理器名新加一种类型时，该类型更早的事件也会补送。
- ``last_seq``：送过或跳过的最大 seq（只做观测，不参与判定）。
- ``attempts`` / ``next_attempt_at`` / ``error_code``：连续失败次数、下次可以重试的时间
  （定宽 UTC 字符串，见 ``server.kernel.events.clock``）与最近一次失败的异常类名；成功后清零。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from server.kernel.events.clock import format_utc, parse_utc
from server.kernel.scope import OWNER_LABEL

if TYPE_CHECKING:
    from collections.abc import Iterable
    from datetime import datetime

    from server.kernel.scope import Scope
    from server.kernel.storage.ports import Storage

CURSOR_COLLECTION = "events.cursor"
"""游标文档所在的集合。"""


@dataclass
class Cursor:
    """一份游标在内存里的样子；``version`` 为 None 表示还没落过库。"""

    version: int | None = None
    positions: dict[str, int] = field(default_factory=dict)
    last_seq: int = 0
    attempts: int = 0
    next_attempt_at: datetime | None = None
    error_code: str | None = None

    def start(self, types: Iterable[str]) -> int:
        """读日志的起点：这些类型位置的最小值，没有的类型算 0。"""
        return min((self.positions.get(t, 0) for t in types), default=0)

    def passed(self, type: str, seq: int) -> bool:
        """这条事件是否已送过（seq 不大于它所属类型的位置）。"""
        return seq <= self.positions.get(type, 0)

    def advance(self, types: Iterable[str], seq: int) -> None:
        """送过或跳过 seq 后，把每个登记类型的位置都推到 ``max(位置, seq)``。"""
        for t in types:
            self.positions[t] = max(self.positions.get(t, 0), seq)
        self.last_seq = max(self.last_seq, seq)

    def succeed(self) -> None:
        """成功送到：清掉失败计数与退避。"""
        self.attempts = 0
        self.next_attempt_at = None
        self.error_code = None

    def fail(self, error_code: str, next_attempt_at: datetime) -> None:
        """失败一次：次数加一，记下下次可重试的时间与异常类名。"""
        self.attempts += 1
        self.next_attempt_at = next_attempt_at
        self.error_code = error_code

    def body(self, handler: str) -> dict[str, Any]:
        """编码成文档体。"""
        at = self.next_attempt_at
        return {
            "handler": handler,
            "positions": dict(self.positions),
            "last_seq": self.last_seq,
            "attempts": self.attempts,
            "next_attempt_at": None if at is None else format_utc(at),
            "error_code": self.error_code,
        }


def decode(version: int, body: dict[str, Any]) -> Cursor:
    """文档体还原成游标；字段缺失或形状不对直接抛错（不悄悄当成从头开始）。"""
    raw_at = body["next_attempt_at"]
    return Cursor(
        version=version,
        positions={str(t): int(s) for t, s in dict(body["positions"]).items()},
        last_seq=int(body["last_seq"]),
        attempts=int(body["attempts"]),
        next_attempt_at=None if raw_at is None else parse_utc(raw_at),
        error_code=body["error_code"],
    )


async def load(storage: Storage, scope: Scope, handler: str) -> Cursor:
    """读这位主人这个处理器的游标；没有就是全新的（从 0 开始）。"""
    doc = await storage.documents.get(scope, CURSOR_COLLECTION, handler)
    if doc is None:
        return Cursor()
    return decode(doc.version, doc.body)


async def save(storage: Storage, scope: Scope, handler: str, cursor: Cursor) -> None:
    """在事务里带期望版本写游标，成功后更新 ``cursor.version``。

    版本不符抛 ``VersionConflict``（说明有别的写者，调用方记日志、下轮重读）。
    """
    async with storage.unit_of_work(scope) as uow:
        doc = await uow.documents.put(scope, CURSOR_COLLECTION, handler, cursor.body(handler),
                                      label=OWNER_LABEL, expected_version=cursor.version)
    cursor.version = doc.version
