"""Google 日历：只碰主人自己的 ``primary`` 日历，只改主人一个人的日程。"""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from plugins.connections.google.client import GoogleApi
from plugins.connections.google.mapping import event_from_google
from server.kernel.connectors.sources import OutwardNotAllowed

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from datetime import datetime

    import httpx

    from plugins.connections._common.grants import GrantSource
    from plugins.connections.google.client import GoogleSession
    from server.kernel.connectors.sources import (
        EventDraft,
        EventPatch,
        ExternalEvent,
    )
    from server.kernel.scope import Scope

EVENTS_URL = "https://www.googleapis.com/calendar/v3/calendars/primary/events"
_NO_NOTIFY = {"sendUpdates": "none"}


def _aware(moment: datetime) -> datetime:
    """要求带时区；不带直接报错，不替调用方猜。"""
    if moment.tzinfo is None:
        raise ValueError("日程时间必须带时区")
    return moment


def _time_body(start: datetime, end: datetime, all_day: bool) -> dict[str, Any]:
    """日程的 ``start``/``end`` 字段；全天按日期写，结束日期至少是开始日期的次日（Google 的结束是开区间）。"""
    _aware(start)
    _aware(end)
    if not all_day:
        return {"start": {"dateTime": start.isoformat()}, "end": {"dateTime": end.isoformat()}}
    first = start.date()
    last = max(end.date(), first + timedelta(days=1))
    return {"start": {"date": first.isoformat()}, "end": {"date": last.isoformat()}}


def _only_owner(emails: Sequence[str], owner_ids: Sequence[str]) -> bool:
    """这些邮箱是否都是主人自己（不分大小写）。"""
    owners = {o.lower() for o in owner_ids}
    return all(e.lower() in owners for e in emails)


def _is_owner_only_item(item: dict[str, Any], owner_ids: Sequence[str]) -> bool:
    """读回的日程是否主人自己组织、参与人也只有主人。"""
    if not item.get("organizer", {}).get("self"):
        return False
    owners = {o.lower() for o in owner_ids}
    return all(a.get("self") is True or str(a.get("email", "")).lower() in owners
               for a in item.get("attendees", []))


class GoogleCalendar:
    """Google 日历（实现 ``CalendarSource``）。"""

    source_id = "google.calendar"

    def __init__(self, http: httpx.AsyncClient, grants: GrantSource, *,
                 clock: Callable[[], datetime]) -> None:
        """``http`` 带出口白名单，``grants`` 由宿主注入；日历不用时钟，签名与各来源一致。"""
        self._api = GoogleApi(http, grants)
        self._clock = clock

    async def list_events(self, scope: Scope, *, start: datetime,
                          end: datetime) -> list[ExternalEvent]:
        """与 [start, end) 有交叠的日程，按开始时间升序（展开重复日程）。"""
        session = self._api.session(scope)
        grant = await session.grant()
        items = await session.pages(EVENTS_URL, "items", params={
            "timeMin": _aware(start).isoformat(), "timeMax": _aware(end).isoformat(),
            "singleEvents": "true", "orderBy": "startTime", "maxResults": 250})
        return [event_from_google(i, source_id=self.source_id, owner_ids=grant.owner_ids)
                for i in items]

    async def create_event(self, scope: Scope, draft: EventDraft) -> ExternalEvent:
        """新建；参与人不全是主人 → ``OutwardNotAllowed``，不发任何写请求。请求体不带参与人。"""
        session = self._api.session(scope)
        grant = await session.grant()
        if not draft.organizer_is_owner or not _only_owner(draft.attendees, grant.owner_ids):
            raise OutwardNotAllowed("第一版只建主人一个人的日程")
        body = {"summary": draft.title,
                "transparency": "opaque" if draft.busy else "transparent",
                **_time_body(draft.start, draft.end, draft.all_day)}
        resp = await session.request("POST", EVENTS_URL, write=True,
                                     params=_NO_NOTIFY, body=body)
        return event_from_google(resp.json(), source_id=self.source_id,
                                 owner_ids=grant.owner_ids)

    async def _owned(self, session: GoogleSession,
                     external_id: str) -> tuple[str, Sequence[str]]:
        """先读回这条，确认是主人一个人的；返回它的地址与主人身份。"""
        grant = await session.grant()
        url = f"{EVENTS_URL}/{quote(external_id, safe='')}"
        item = (await session.request("GET", url)).json()
        if not _is_owner_only_item(item, grant.owner_ids):
            raise OutwardNotAllowed("这条日程有别人参与或不是主人组织的，要主人自己来")
        return url, grant.owner_ids

    async def update_event(self, scope: Scope, external_id: str,
                           patch: EventPatch) -> ExternalEvent:
        """改；只改主人一个人的日程，补丁里带非主人参与人也拒。"""
        session = self._api.session(scope)
        url, owner_ids = await self._owned(session, external_id)
        if patch.attendees is not None and not _only_owner(patch.attendees, owner_ids):
            raise OutwardNotAllowed("第一版不替主人把别人加进日程")
        body: dict[str, Any] = {}
        if patch.title is not None:
            body["summary"] = patch.title
        if patch.busy is not None:
            body["transparency"] = "opaque" if patch.busy else "transparent"
        if patch.start is not None and patch.end is not None:
            body.update(_time_body(patch.start, patch.end, bool(patch.all_day)))
        elif patch.start is not None or patch.end is not None:
            raise ValueError("改时间要同时给开始与结束")
        resp = await session.request("PATCH", url, write=True, params=_NO_NOTIFY, body=body)
        return event_from_google(resp.json(), source_id=self.source_id, owner_ids=owner_ids)

    async def delete_event(self, scope: Scope, external_id: str) -> None:
        """删；只删主人一个人的日程。"""
        session = self._api.session(scope)
        url, _ = await self._owned(session, external_id)
        await session.request("DELETE", url, write=True, params=_NO_NOTIFY)
