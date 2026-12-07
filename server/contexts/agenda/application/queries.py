"""事务的查询：「更多」四栏的列表、今天、撞车、同步状态。只读主人自己的数据，不过闸。

列表一律返回 ``{"items": [...], "unavailable_sources": [...]}``：后者写明这次哪一家来源没读到
（只有待办与日程会读外部来源）。每条带 ``trust``，``external`` 的界面上标「来自外部，待核实」。
"""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from server.contexts.agenda.application.commanding import OptionalTime, Time, as_input
from server.contexts.agenda.application.reader import AgendaReader
from server.contexts.agenda.application.store import AgendaStore
from server.contexts.agenda.application.views import conflict_json, record_json
from server.contexts.agenda.domain.records import (
    CommitmentRecord,
    InvitationRecord,
    MatterRecord,
    ReminderRecord,
    check_span,
)
from server.contexts.agenda.domain.timing import local_day
from server.kernel.commands import QuerySpec
from server.kernel.export import label_row

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from datetime import datetime

    from server.contexts.agenda.application.ports import PortsFn
    from server.contexts.agenda.application.store import Kind
    from server.kernel.scope import Scope

LIST_DAYS = 7
"""日程列表缺省看几天（从主人当地今天 0 点起）。"""


class _Params(BaseModel):
    """查询参数的基类：多出字段报错。"""

    model_config = ConfigDict(extra="forbid")


class NoParams(_Params):
    """没有参数的查询。"""


class TodoParams(_Params):
    """``agenda.list_todos``。"""

    status: Literal["open", "done"] | None = None
    due_before: OptionalTime = None


class EventParams(_Params):
    """``agenda.list_events``：缺省是主人当地今天起 7 天。"""

    start: OptionalTime = None
    end: OptionalTime = None


class ConflictParams(_Params):
    """``agenda.conflicts``：阈值缺省取 ``v1.agenda.tight_gap_minutes``。"""

    start: Time
    end: Time
    tight_minutes: int | None = Field(None, ge=0, le=1440)


class StatusParams(_Params):
    """按状态过滤的列表（提醒、事项、承诺、邀请草稿）。"""

    status: str | None = Field(None, max_length=32)


type Handler = Callable[[Scope, BaseModel], Awaitable[Any]]


class AgendaQueries:
    """查询处理函数。"""

    def __init__(self, ports: PortsFn) -> None:
        """注入端口工厂。"""
        self._ports = ports
        self._reader = AgendaReader(ports)

    async def todos(self, scope: Scope, params: BaseModel) -> dict[str, Any]:
        """合并后的待办。"""
        p = as_input(TodoParams, params)
        views, unavailable = await self._reader.list_todos(scope, status=p.status,
                                                           due_before=p.due_before)
        return {"items": [v.as_json() for v in views], "unavailable_sources": list(unavailable)}

    async def events(self, scope: Scope, params: BaseModel) -> dict[str, Any]:
        """合并后的日程。"""
        p = as_input(EventParams, params)
        start, end = await self._window(scope, p.start, p.end)
        views, unavailable = await self._reader.list_events(scope, start, end)
        return {"items": [v.as_json() for v in views], "unavailable_sources": list(unavailable)}

    async def _window(self, scope: Scope, start: datetime | None,
                      end: datetime | None) -> tuple[datetime, datetime]:
        """日程列表的区间：没给的按主人当地今天 0 点起 7 天补上。"""
        ports = self._ports()
        _, today, _ = local_day(ports.clock(), (await ports.profiles.profile(scope)).timezone)
        begin = start or today
        finish = end or begin + timedelta(days=LIST_DAYS)
        check_span(begin, finish)
        return begin, finish

    async def today(self, scope: Scope, params: BaseModel) -> dict[str, Any]:
        """主人当地今天。"""
        return (await self._reader.today(scope)).as_json()

    async def conflicts(self, scope: Scope, params: BaseModel) -> dict[str, Any]:
        """区间里的撞车。"""
        p = as_input(ConflictParams, params)
        check_span(p.start, p.end)
        found, unavailable = await self._reader.conflicts(scope, p.start, p.end,
                                                          tight_minutes=p.tight_minutes)
        return {"items": [conflict_json(c) for c in found],
                "unavailable_sources": list(unavailable)}

    async def sync_status(self, scope: Scope, params: BaseModel) -> dict[str, Any]:
        """还在等写进正本的待办与日程。"""
        store = AgendaStore(self._ports().storage)
        pending: list[dict[str, Any]] = []
        for kind in ("todo", "event"):
            for doc in await store.all(scope, kind, where={"sync": "pending_push"}):
                body = doc.body
                pending.append({"kind": kind, "id": doc.id, "title": body["title"],
                                "target_source": body["target_source"],
                                "attempts": body["attempts"],
                                "last_error_code": body["last_error_code"]})
        return {"pending": pending}

    def listing(self, kind: Kind, record_type: Any, order_by: str) -> Handler:
        """本地条目的列表（按状态过滤）。"""

        async def handle(scope: Scope, params: BaseModel) -> dict[str, Any]:
            """列出这一种。"""
            p = as_input(StatusParams, params)
            where = None if p.status is None else {"status": p.status}
            docs = await AgendaStore(self._ports().storage).all(scope, kind, where=where,
                                                                order_by=order_by)
            items = [{**record_json(record_type.from_body(d.id, d.body)),
                      "trust": d.label.trust, "label": label_row(d.label)} for d in docs]
            return {"items": items, "unavailable_sources": []}

        return handle


def specs(ports: PortsFn) -> list[QuerySpec]:
    """事务的全部查询。"""
    q = AgendaQueries(ports)
    return [
        QuerySpec("agenda.list_todos", TodoParams, q.todos),
        QuerySpec("agenda.list_events", EventParams, q.events),
        QuerySpec("agenda.list_reminders", StatusParams,
                  q.listing("reminder", ReminderRecord, "due_at")),
        QuerySpec("agenda.list_matters", StatusParams, q.listing("matter", MatterRecord, "title")),
        QuerySpec("agenda.list_commitments", StatusParams,
                  q.listing("commitment", CommitmentRecord, "due_at")),
        QuerySpec("agenda.list_invitations", StatusParams,
                  q.listing("invitation", InvitationRecord, "start")),
        QuerySpec("agenda.today", NoParams, q.today),
        QuerySpec("agenda.conflicts", ConflictParams, q.conflicts),
        QuerySpec("agenda.sync_status", NoParams, q.sync_status),
    ]


__all__ = ["AgendaQueries", "specs"]
