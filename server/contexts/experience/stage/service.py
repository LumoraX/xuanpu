"""舞台查询：最近的真实动作，或某个 seq 之后的增量。"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from server.contexts.experience.stage.mapping import STAGE_RULES, stage_event
from server.kernel.commands import CommandNotFound

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from server.contexts.agenda.api import AgendaApi, Todo
    from server.kernel.commands import CommandBus
    from server.kernel.events.ports import EventReader
    from server.kernel.owner.ports import OwnerProfiles
    from server.kernel.scope import Scope

_log = logging.getLogger(__name__)
_NO_DUE = datetime.max.replace(tzinfo=UTC)
_MATTERS_LIMIT = 12

_WINDOW = 1000
"""往回找最近事件时，每窗覆盖的 seq 个数，也是每页读取条数。"""
_TYPES = tuple(STAGE_RULES)


def _todo_sort_key(todo: Todo, now: datetime) -> tuple[int, datetime, str]:
    """看板待办排序：已逾期最前（按逾期最早排），其次有截止按先后，无截止在后。"""
    overdue = todo.due is not None and todo.due < now
    return (0 if overdue else 1, todo.due or _NO_DUE, todo.id)


def _world_has_items(world: dict[str, Any]) -> bool:
    """舞台世界里是否有任意可展示项；全空时不附带 ``world`` 键。"""
    return bool(world.get("todos") or world.get("events") or world.get("reminders")
                or world.get("matters") or world.get("booksCount"))


async def load_stage_world(scope: Scope, *, agenda: Callable[[], AgendaApi],
                           bus: Callable[[], CommandBus],
                           clock: Callable[[], datetime]) -> dict[str, Any]:
    """为舞台皮肤（小院 / 控制中心等）拉取真实世界状态：全部未完成待办（含逾期）、今日日程与提醒、活跃事项与资料数。"""
    now = clock()
    api = agenda()
    open_todos = sorted(await api.list_todos(scope, status="open"),
                        key=lambda t: _todo_sort_key(t, now))
    todos = [{
        "id": t.id, "title": t.title, "done": False,
        "due": None if t.due is None else t.due.isoformat(),
        "overdue": t.due is not None and t.due < now,
    } for t in open_todos]
    today = await api.today(scope)
    events = [{
        "id": e.id, "title": e.title,
        "start": e.start.isoformat(), "end": e.end.isoformat(),
    } for e in today.events]
    reminders = [{
        "id": r.id, "title": r.text, "at": r.at.isoformat(),
    } for r in today.reminders if r.status != "cancelled"]
    matters: list[dict[str, Any]] = []
    files_count = 0
    try:
        listed = await bus().query(scope, "agenda.list_matters", {"status": "active"})
        matters = [{
            "id": str(m.get("id") or ""), "title": str(m.get("title") or ""),
            "status": str(m.get("status") or "active"),
        } for m in listed.get("items", ())[:_MATTERS_LIMIT]]
    except CommandNotFound:
        pass
    try:
        files = await bus().query(scope, "vault.files", {})
        files_count = len(files.get("items", ()))
    except CommandNotFound:
        pass
    return {
        "todos": todos, "events": events, "reminders": reminders,
        "matters": matters, "booksCount": len(matters) + files_count,
    }


class StageService:
    """按主人读事件日志，映射成舞台事件；用调用者自己的作用域读。"""

    def __init__(self, reader: Callable[[], EventReader],
                 profiles: Callable[[], OwnerProfiles], *, recent: int = 200,
                 world_loader: Callable[[Scope], Awaitable[dict[str, Any]]] | None = None) -> None:
        """注入读事件、读资料与可选的舞台世界状态加载器；``recent`` 是不带游标时给的条数。"""
        self._reader = reader
        self._profiles = profiles
        self._recent = recent
        self._world_loader = world_loader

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
        out: dict[str, Any] = {
            "events": events[-self._recent:] if self._recent else [],
            "last_seq": head,
        }
        if self._world_loader is not None:
            try:
                world = await self._world_loader(scope)
                if _world_has_items(world):
                    out["world"] = world
            except Exception as exc:  # 舞台世界状态读不到不影响事件流展示，记警告
                _log.warning("舞台世界状态取不到 error=%s", type(exc).__name__)
        return out
