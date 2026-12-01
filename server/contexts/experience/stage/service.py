"""舞台查询：最近的真实动作，或某个 seq 之后的增量。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from server.contexts.experience.stage.mapping import STAGE_RULES, stage_event

if TYPE_CHECKING:
    from collections.abc import Callable

    from server.kernel.events.ports import EventReader
    from server.kernel.owner.ports import OwnerProfiles
    from server.kernel.scope import Scope

_WINDOW = 1000
"""往回找最近事件时，每窗覆盖的 seq 个数，也是每页读取条数。"""
_TYPES = tuple(STAGE_RULES)


class StageService:
    """按主人读事件日志，映射成舞台事件；用调用者自己的作用域读。"""

    def __init__(self, reader: Callable[[], EventReader],
                 profiles: Callable[[], OwnerProfiles], *, recent: int = 200) -> None:
        """注入读事件与读资料的取用函数；``recent`` 是不带游标时给的条数。"""
        self._reader = reader
        self._profiles = profiles
        self._recent = recent

    async def _head(self, reader: EventReader, scope: Scope) -> int:
        """日志头（最大 seq）：先倍增再二分，只用 ``read(limit=1)`` 探有无。"""
        async def has_after(x: int) -> bool:
            """seq 大于 ``x`` 的事件还有没有。"""
            return bool(await reader.read(scope, after_seq=x, limit=1))

        if not await has_after(0):
            return 0
        lo, hi = 0, 1  # lo 之后一定有；hi 之后不一定
        while await has_after(hi):
            lo, hi = hi, hi * 2
        # 不变量：lo 之后有、hi 之后没有，头在 [lo+1, hi]
        while hi - lo > 1:
            mid = (lo + hi) // 2
            if await has_after(mid):
                lo = mid
            else:
                hi = mid
        return hi

    async def _range(self, reader: EventReader, scope: Scope, locale: str, *,
                     after: int, upto: int) -> list[dict[str, Any]]:
        """映射 seq 在 ``(after, upto]`` 的事件，升序；分页读表内类型。"""
        out: list[dict[str, Any]] = []
        cursor = after
        while cursor < upto:
            page = await reader.read(scope, after_seq=cursor, limit=_WINDOW, types=_TYPES)
            if not page:
                break
            cursor = page[-1].seq
            for envelope in page:
                if envelope.seq > upto:
                    return out
                staged = stage_event(envelope, locale=locale)
                if staged is not None:
                    out.append(staged)
        return out

    async def stage(self, scope: Scope, *, after_seq: int | None) -> dict[str, Any]:
        """舞台事件与 ``last_seq``。

        ``after_seq`` 给了就返回它之后的全部；不给就返回最近 ``recent`` 条。
        ``last_seq`` 总是读取时的日志头（不低于 ``after_seq``），客户端下次从它起读。
        """
        reader = self._reader()
        locale = (await self._profiles().profile(scope)).locale
        head = await self._head(reader, scope)  # 先定头，再读，读不到头之后的
        if after_seq is not None:
            events = await self._range(reader, scope, locale, after=after_seq, upto=head)
            return {"events": events, "last_seq": max(head, after_seq)}
        events = []
        hi = head
        while len(events) < self._recent and hi > 0:
            lo = max(0, hi - _WINDOW)
            # 更早的窗放在前面，保持整体升序
            events = await self._range(reader, scope, locale, after=lo, upto=hi) + events
            hi = lo
        return {"events": events[-self._recent:] if self._recent else [], "last_seq": head}
