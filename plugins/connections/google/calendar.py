"""Google 日历：只碰主人自己的 ``primary`` 日历，只改主人一个人的日程。"""

from __future__ import annotations

import hashlib
from datetime import timedelta
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from plugins.connections._common.errors import WriteConflict, parse_written
from plugins.connections._common.text import check_patch_times
from plugins.connections.google.client import GoogleApi
from plugins.connections.google.mapping import event_from_google
from server.kernel.connectors.sources import OutwardNotAllowed, SourceWriteFailed, check_timezone
from server.kernel.errors import NotFoundError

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


def event_id_for(client_id: str) -> str:
    """``client_id`` 对应的 Google 自定义事件 id：sha256 十六进制（只含 0-9a-f，合 base32hex 规则）。"""
    return hashlib.sha256(client_id.encode()).hexdigest()


def _time_body(start: datetime, end: datetime, all_day: bool,
               timezone: str | None = None) -> dict[str, Any]:
    """日程的 ``start``/``end`` 字段；全天按日期写，结束日期至少是开始日期的次日（Google 的结束是开区间）。

    ``timezone`` 给了就写进 ``timeZone``（全天日程没有时区概念，不写）。
    """
    _aware(start)
    _aware(end)
    check_timezone(timezone)
    if not all_day:
        zone = {} if timezone is None else {"timeZone": timezone}
        return {"start": {"dateTime": start.isoformat(), **zone},
                "end": {"dateTime": end.isoformat(), **zone}}
    first = start.date()
    last = max(end.date(), first + timedelta(days=1))
    return {"start": {"date": first.isoformat()}, "end": {"date": last.isoformat()}}


def _patched_times(start_at: datetime, end_at: datetime, patch: EventPatch,
                   item: dict[str, Any]) -> dict[str, Any]:
    """补丁里的新时间；没给全天、时区的，沿用对方那条原来的（不把全天日程悄悄改成定时的）。"""
    start = item.get("start") or {}
    all_day = patch.all_day if patch.all_day is not None else "date" in start
    timezone = patch.timezone if patch.timezone is not None else start.get("timeZone")
    return _time_body(start_at, end_at, all_day, timezone)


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
    dedupes_client_id = True
    """给了 ``client_id`` 时用自定义事件 id，重发由 Google 回 409 去重。"""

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
        body: dict[str, Any] = {
            "summary": draft.title, "transparency": "opaque" if draft.busy else "transparent",
            **_time_body(draft.start, draft.end, draft.all_day, draft.timezone)}
        if draft.notes is not None:
            body["description"] = draft.notes
        if draft.client_id is not None:
            body["id"] = event_id_for(draft.client_id)
        try:
            resp = await session.request("POST", EVENTS_URL, write=True,
                                         params=_NO_NOTIFY, body=body)
        except WriteConflict:
            if draft.client_id is None:
                raise
            return await self._existing(session, body["id"], grant.owner_ids)
        return parse_written(lambda: event_from_google(
            resp.json(), source_id=self.source_id, owner_ids=grant.owner_ids))

    async def _existing(self, session: GoogleSession, event_id: str,
                        owner_ids: Sequence[str]) -> ExternalEvent:
        """409 之后读回已有的那条；读回是已取消的，说明主人删过，不悄悄复活。"""
        item = await self._fetch(session, event_id)
        if item is None:
            raise SourceWriteFailed(False, "这个 client_id 对应的日程已被删除")
        return event_from_google(item, source_id=self.source_id, owner_ids=owner_ids)

    async def _fetch(self, session: GoogleSession, event_id: str) -> dict[str, Any] | None:
        """读一条原始日程；404 或已取消返回 None。"""
        try:
            resp = await session.request("GET", f"{EVENTS_URL}/{quote(event_id, safe='')}")
        except NotFoundError:
            return None
        item: dict[str, Any] = resp.json()
        return None if item.get("status") == "cancelled" else item

    async def get_event(self, scope: Scope, external_id: str) -> ExternalEvent | None:
        """取一条；404 或已取消返回 None。"""
        session = self._api.session(scope)
        grant = await session.grant()
        item = await self._fetch(session, external_id)
        if item is None:
            return None
        return event_from_google(item, source_id=self.source_id, owner_ids=grant.owner_ids)

    async def _owned(self, session: GoogleSession,
                     external_id: str) -> tuple[str, Sequence[str], dict[str, Any]]:
        """先读回这条，确认是主人一个人的；返回它的地址、主人身份与读回的原样。"""
        grant = await session.grant()
        url = f"{EVENTS_URL}/{quote(external_id, safe='')}"
        item = (await session.request("GET", url)).json()
        if not _is_owner_only_item(item, grant.owner_ids):
            raise OutwardNotAllowed("这条日程有别人参与或不是主人组织的，要主人自己来")
        return url, grant.owner_ids, item

    async def update_event(self, scope: Scope, external_id: str,
                           patch: EventPatch) -> ExternalEvent:
        """改；只改主人一个人的日程，补丁里带非主人参与人也拒。"""
        check_patch_times(patch.start, patch.end, patch.all_day, patch.timezone)
        session = self._api.session(scope)
        url, owner_ids, item = await self._owned(session, external_id)
        if patch.attendees is not None and not _only_owner(patch.attendees, owner_ids):
            raise OutwardNotAllowed("第一版不替主人把别人加进日程")
        body: dict[str, Any] = {}
        if patch.title is not None:
            body["summary"] = patch.title
        if patch.busy is not None:
            body["transparency"] = "opaque" if patch.busy else "transparent"
        if patch.notes is not None:
            body["description"] = patch.notes
        if patch.start is not None and patch.end is not None:
            body.update(_patched_times(patch.start, patch.end, patch, item))
        resp = await session.request("PATCH", url, write=True, params=_NO_NOTIFY, body=body)
        return parse_written(lambda: event_from_google(
            resp.json(), source_id=self.source_id, owner_ids=owner_ids))

    async def delete_event(self, scope: Scope, external_id: str) -> None:
        """删；只删主人一个人的日程。"""
        session = self._api.session(scope)
        url, _, _ = await self._owned(session, external_id)
        await session.request("DELETE", url, write=True, params=_NO_NOTIFY)
