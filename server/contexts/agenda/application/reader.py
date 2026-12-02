"""读模型：合并视图、撞车、按主人时区的「今天」，以及把引用认回本地文档或链接。

- 日程、待办是本地文档加上每一家已连来源读来的条目，按 ``(source_id, external_id)`` 与链接对上，
  同一条只出现一次（设计稿 5.2）；某一家读不到时其余照常，不可用名单写明哪一家。
- 撞车对合并后的日程做，去掉全天的与主人标为空闲的（设计稿 5.4）。
- 「今天」按 ``OwnerProfiles`` 里主人的时区与注入的时钟定当地今天的起止（设计稿 5.5）。

端口包在每次调用时才经 ``PortsFn`` 取（组合模块里第一次调用时才从 ``Composer`` 拿）。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal

from server.contexts.agenda.application.sources import gateway_for
from server.contexts.agenda.application.store import AgendaStore, kind_of
from server.contexts.agenda.application.views import (
    EventView,
    TodayView,
    TodoView,
    event_from_external,
    event_from_local,
    todo_from_external,
    todo_from_local,
)
from server.contexts.agenda.domain.conflicts import Slot, detect_conflicts, involving
from server.contexts.agenda.domain.records import (
    CommitmentRecord,
    LinkRecord,
    ReminderRecord,
    external_ref,
    parse_external_ref,
)
from server.contexts.agenda.domain.timing import local_day
from server.kernel.errors import NotFoundError

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from server.contexts.agenda.api import Conflict
    from server.contexts.agenda.application.ports import PortsFn
    from server.kernel.scope import Label, Scope
    from server.kernel.storage.ports import Document

_DAY = timedelta(days=1)
_NO_DUE = datetime.max.replace(tzinfo=UTC)
"""排序用：没有期限的待办排在最后。"""


@dataclass(frozen=True)
class Resolved:
    """一个引用认出来是什么。

    Attributes:
        local: 本地文档（没连正本或还没写进去的）；是外部条目时为 None。
        link: 写进正本的条目的链接；没有链接（来源那边原有的）或是本地文档时为 None。
        source_id: 外部条目的来源 id；本地文档为 None。
        external_id: 外部条目在来源那边的 id；本地文档为 None。
    """

    local: Document | None
    link: Document | None
    source_id: str | None
    external_id: str | None


def _iso(moment: datetime) -> str:
    """存储里比较用的 UTC ISO 字符串（与记录正文的存法一致）。"""
    return moment.astimezone(UTC).isoformat()


def _window(start: datetime, end: datetime) -> dict[str, str]:
    """``where`` 里 [start, end) 的条件。"""
    return {"$gte": _iso(start), "$lt": _iso(end)}


def _detect(events: Iterable[EventView], tight_minutes: int) -> list[Conflict]:
    """对合并后的日程判撞车：全天的、主人标为空闲的不算。"""
    slots = [Slot(e.ref, e.start, e.end) for e in events if not e.all_day and e.busy]
    return detect_conflicts(slots, tight_minutes)


def _due_before(due: datetime | None, bound: datetime | None) -> bool:
    """``bound`` 为空时都要；否则只要有期限且早于它的。"""
    return bound is None or (due is not None and due < bound)


def _todo_order(todo: TodoView) -> tuple[bool, datetime, str]:
    """待办的排序：有期限的按期限在前，没期限的在后，同时间按引用。"""
    return (todo.due is None, todo.due or _NO_DUE, todo.ref)


def _expect_local_kind(ref: str, kind: Literal["todo", "event"]) -> None:
    """本地 id 的前缀必须是这一种；认不出或不是这一种都当不存在。

    Raises:
        NotFoundError: 前缀不认识，或不是 ``kind`` 的 id。
    """
    try:
        found = kind_of(ref)
    except ValueError as exc:
        raise NotFoundError(f"{kind} {ref} 不存在") from exc
    if found != kind:
        raise NotFoundError(f"{kind} {ref} 不存在")


class AgendaReader:
    """事务的读模型：查询、命令结果、「今天」都从这里读。"""

    def __init__(self, ports: PortsFn) -> None:
        """注入端口包工厂（用时才调）。"""
        self._ports = ports

    async def _links(self, store: AgendaStore, scope: Scope, kind: Literal["todo", "event"],
                     external_ids: Sequence[str]) -> dict[str, Document]:
        """这些外部条目对应的链接，按外部引用（链接的 id）索引。"""
        if not external_ids:
            return {}
        where = {"kind": kind, "external_id": {"$in": sorted(set(external_ids))}}
        return {doc.id: doc for doc in await store.all(scope, "link", where=where)}

    async def list_events(self, scope: Scope, start: datetime,
                          end: datetime) -> tuple[list[EventView], tuple[str, ...]]:
        """与 [start, end) 有交集的日程：本地加外部，按 ``(start, ref)`` 排；附这次没读到的来源。"""
        ports = self._ports()
        store = AgendaStore(ports.storage)
        # 存储只能按一个字段筛范围：先按开始早于 end 取，再在这里按结束晚于 start 过滤
        docs = await store.all(scope, "event", where={"start": {"$lt": _iso(end)}})
        views = [event_from_local(doc) for doc in docs]
        external, unavailable = await gateway_for(ports).read_events(scope, start, end)
        links = await self._links(store, scope, "event", [e.external_id for e in external])
        views += [event_from_external(e, links.get(external_ref(e.source_id, e.external_id)))
                  for e in external]
        # 外部来源不一定守区间：本地与外部一律再按 [start, end) 过一遍
        views = [v for v in views if v.start < end and v.end > start]
        views.sort(key=lambda v: (v.start, v.ref))
        return views, unavailable

    async def list_todos(self, scope: Scope, *, status: Literal["open", "done"] | None = None,
                         due_before: datetime | None = None,
                         ) -> tuple[list[TodoView], tuple[str, ...]]:
        """待办：本地加外部；按状态、``due_before``（只要有期限且早于它的）过滤。

        排序：有期限的按期限在前，没期限的在后，同时间按引用。``status`` 不是 ``open`` 时
        外部也读已完成的。
        """
        ports = self._ports()
        store = AgendaStore(ports.storage)
        docs = await store.all(scope, "todo", where=None if status is None else {"status": status})
        views = [todo_from_local(doc) for doc in docs]
        external, unavailable = await gateway_for(ports).read_todos(
            scope, include_done=status != "open")
        links = await self._links(store, scope, "todo", [t.external_id for t in external])
        views += [todo_from_external(t, links.get(external_ref(t.source_id, t.external_id)))
                  for t in external]
        views = [v for v in views if (status is None or v.status == status)
                 and _due_before(v.due, due_before)]
        views.sort(key=_todo_order)
        return views, unavailable

    async def conflicts(self, scope: Scope, start: datetime, end: datetime, *,
                        tight_minutes: int | None = None,
                        ) -> tuple[list[Conflict], tuple[str, ...]]:
        """[start, end) 内合并日程的撞车；阈值缺省取 ``v1.agenda.tight_gap_minutes``。"""
        tight = self._ports().settings.tight_gap_minutes if tight_minutes is None \
            else tight_minutes
        events, unavailable = await self.list_events(scope, start, end)
        return _detect(events, tight), unavailable

    async def conflicts_around(self, scope: Scope, ref: str, start: datetime,
                               end: datetime) -> list[Conflict]:
        """牵涉某条日程的撞车：在 [start-1天, end+1天) 里算（读不到的来源已由网关记 warning）。"""
        found, _ = await self.conflicts(scope, start - _DAY, end + _DAY)
        return involving(found, ref)

    async def conflicts_with(self, scope: Scope, ref: str, start: datetime, end: datetime, *,
                             replacing: str | None = None) -> list[Conflict]:
        """一条日程（还没写下，或改了时间）放进日程表后牵涉它的撞车。

        在 [start-1天, end+1天) 里取合并日程，去掉 ``ref`` 自己与 ``replacing``（改之前那一份的
        引用），换上新的时间再比；全天、标为空闲的不算。读不到的来源已由网关记 warning。
        """
        events, _ = await self.list_events(scope, start - _DAY, end + _DAY)
        slots = [Slot(v.ref, v.start, v.end) for v in events
                 if not v.all_day and v.busy and v.ref not in (ref, replacing)]
        slots.append(Slot(ref, start, end))
        found = detect_conflicts(slots, self._ports().settings.tight_gap_minutes)
        return involving(found, ref)

    async def today(self, scope: Scope) -> TodayView:
        """主人当地今天的概览：日程、提醒、到期与逾期的待办、到期承诺、撞车、没读到的来源。"""
        ports = self._ports()
        profile = await ports.profiles.profile(scope)
        day, begin, finish = local_day(ports.clock(), profile.timezone)
        events, events_unavailable = await self.list_events(scope, begin, finish)
        todos, todos_unavailable = await self.list_todos(scope, status="open",
                                                         due_before=finish)
        store = AgendaStore(ports.storage)
        commitments = await self._commitments(store, scope, begin, finish)
        return TodayView(
            date=day, timezone=profile.timezone, events=tuple(events),
            reminders=tuple(await self._reminders(store, scope, begin, finish)),
            todos_due=tuple(todos),
            overdue=frozenset(t.ref for t in todos if t.due is not None and t.due < begin),
            commitments_due=tuple(c for c, _ in commitments),
            conflicts=tuple(_detect(events, ports.settings.tight_gap_minutes)),
            unavailable_sources=tuple(dict.fromkeys((*events_unavailable,
                                                     *todos_unavailable))),
            commitment_labels={c.id: label for c, label in commitments})

    async def _reminders(self, store: AgendaStore, scope: Scope, begin: datetime,
                         finish: datetime) -> list[ReminderRecord]:
        """[begin, finish) 里到点、没取消的提醒，按到点时间排。"""
        docs = await store.all(scope, "reminder", where={"due_at": _window(begin, finish)})
        found = [ReminderRecord.from_body(d.id, d.body) for d in docs]
        found = [r for r in found if r.status != "cancelled" and begin <= r.due_at < finish]
        return sorted(found, key=lambda r: (r.due_at, r.id))

    async def _commitments(self, store: AgendaStore, scope: Scope, begin: datetime,
                           finish: datetime) -> list[tuple[CommitmentRecord, Label]]:
        """[begin, finish) 里到期、还开着的承诺（连同文档上的标签），按到期时间排。"""
        where: dict[str, Any] = {"status": "open", "due_at": _window(begin, finish)}
        found = [(CommitmentRecord.from_body(d.id, d.body), d.label)
                 for d in await store.all(scope, "commitment", where=where)]
        found = [(c, label) for c, label in found if begin <= c.due_at < finish]
        return sorted(found, key=lambda pair: (pair[0].due_at, pair[0].id))

    async def resolve(self, scope: Scope, kind: Literal["todo", "event"], ref: str) -> Resolved:
        """把命令收到的引用认出来：外部引用直接拆；本地 id 先查文档，没有再查旧 id 的链接。

        Raises:
            NotFoundError: 认不出、不是这一种，或（本主人名下）既没有文档也没有链接。
        """
        store = AgendaStore(self._ports().storage)
        parsed = parse_external_ref(ref)
        if parsed is not None:
            link = await store.get(scope, "link", ref)
            if link is not None and link.body.get("kind") != kind:
                raise NotFoundError(f"{kind} {ref} 不存在")
            return Resolved(None, link, parsed[0], parsed[1])
        _expect_local_kind(ref, kind)
        local = await store.get(scope, kind, ref)
        if local is not None:
            return Resolved(local, None, None, None)
        # 重试成功后本地文档已转成链接：旧的本地 id 仍认得
        old = await store.link_for_local(scope, ref)
        if old is None:
            raise NotFoundError(f"{kind} {ref} 不存在")
        linked = LinkRecord.from_body(old.id, old.body)
        if linked.kind != kind:
            raise NotFoundError(f"{kind} {ref} 不存在")
        return Resolved(None, old, linked.source_id, linked.external_id)


__all__ = ["AgendaReader", "Resolved"]
