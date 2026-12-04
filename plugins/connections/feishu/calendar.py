"""飞书日历：只碰主人自己的主日历，只改主人一个人的日程。"""

from __future__ import annotations

import hashlib
from datetime import timedelta
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from plugins.connections._common.errors import SourceUnavailable, parse_written
from plugins.connections._common.text import check_patch_times
from plugins.connections.feishu.client import FeishuApi
from plugins.connections.feishu.mapping import attendee_ids, event_from_feishu
from server.kernel.connectors.sources import OutwardNotAllowed, check_timezone
from server.kernel.errors import NotFoundError

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from datetime import datetime

    import httpx

    from plugins.connections._common.grants import GrantSource
    from plugins.connections.feishu.client import FeishuSession
    from server.kernel.connectors.sources import EventDraft, EventPatch, ExternalEvent
    from server.kernel.scope import Scope

_NO_NOTIFY = {"need_notification": "false"}
_PAGE = 50


def _aware(moment: datetime) -> datetime:
    """要求带时区；不带直接报错，不替调用方猜。"""
    if moment.tzinfo is None:
        raise ValueError("日程时间必须带时区")
    return moment


def idempotency_key_for(client_id: str) -> str:
    """``client_id`` 对应的飞书 ``idempotency_key``：sha256 十六进制（64 位，合 32 到 128 的限制）。"""
    return hashlib.sha256(client_id.encode()).hexdigest()


def _time_body(start: datetime, end: datetime, all_day: bool,
               timezone: str | None = None) -> dict[str, Any]:
    """日程的 ``start_time``/``end_time``：全天按日期写（结束日期至少是开始次日），否则秒级时间戳。"""
    _aware(start)
    _aware(end)
    check_timezone(timezone)
    if all_day:
        first = start.date()
        last = max(end.date(), first + timedelta(days=1))
        return {"start_time": {"date": first.isoformat()}, "end_time": {"date": last.isoformat()}}
    zone = timezone or "UTC"
    return {"start_time": {"timestamp": str(int(start.timestamp())), "timezone": zone},
            "end_time": {"timestamp": str(int(end.timestamp())), "timezone": zone}}


def _patched_times(start_at: datetime, end_at: datetime, patch: EventPatch,
                   item: dict[str, Any]) -> dict[str, Any]:
    """补丁里的新时间；没给全天、时区的，沿用对方那条原来的（不把全天改成定时、不把时区改成 UTC）。"""
    start = item.get("start_time") or {}
    all_day = patch.all_day if patch.all_day is not None else "date" in start
    timezone = patch.timezone if patch.timezone is not None else start.get("timezone")
    return _time_body(start_at, end_at, all_day, timezone)


def _only_owner(ids: Sequence[str], owner_ids: Sequence[str]) -> bool:
    """这些身份（open_id 或邮箱）是否都是主人自己（不分大小写）。"""
    owners = {o.lower() for o in owner_ids}
    return all(i.lower() in owners for i in ids)


class FeishuCalendar:
    """飞书日历（实现 ``CalendarSource``）。"""

    source_id = "feishu.calendar"
    dedupes_client_id = True
    """给了 ``client_id`` 时带 ``idempotency_key``，重发由飞书去重。"""

    def __init__(self, http: httpx.AsyncClient, grants: GrantSource, *,
                 clock: Callable[[], datetime]) -> None:
        """``http`` 带出口白名单，``grants`` 由宿主注入；日历不用时钟，签名与各来源一致。"""
        self._api = FeishuApi(http, grants)
        self._clock = clock

    async def _calendar_id(self, session: FeishuSession) -> str:
        """主日历的 id。"""
        data = await session.request("POST", "/calendar/v4/calendars/primary")
        try:
            return str(data["calendars"][0]["calendar"]["calendar_id"])
        except (KeyError, IndexError, TypeError) as exc:
            raise SourceUnavailable("飞书没有返回主日历", retryable=False) from exc

    async def _attendee_items(self, session: FeishuSession, cid: str,
                              eid: str) -> list[dict[str, Any]]:
        """一条日程的参与人原样（读主人的回应、组织者要用）。"""
        return await session.pages(f"/calendar/v4/calendars/{cid}/events/{eid}/attendees",
                                   "items", params={"user_id_type": "open_id",
                                                    "page_size": _PAGE})

    async def _attendees(self, session: FeishuSession, cid: str, eid: str) -> tuple[str, ...]:
        """一条日程的参与人标识。"""
        return attendee_ids(await self._attendee_items(session, cid, eid))

    async def _event(self, session: FeishuSession, cid: str, item: dict[str, Any]
                     ) -> ExternalEvent:
        """读回的一条日程连同参与人映射成 ``ExternalEvent``（含主人的回应与组织者）。"""
        grant = await session.grant()
        items = await self._attendee_items(session, cid, quote(item["event_id"], safe=""))
        return event_from_feishu(item, source_id=self.source_id, calendar_id=cid,
                                 attendees=attendee_ids(items), attendee_items=items,
                                 owner_ids=grant.owner_ids)

    async def list_events(self, scope: Scope, *, start: datetime,
                          end: datetime) -> list[ExternalEvent]:
        """与 [start, end) 有交叠的日程，按开始时间升序；每条再读一次参与人。"""
        session = self._api.session(scope)
        cid = await self._calendar_id(session)
        items = await session.pages(f"/calendar/v4/calendars/{cid}/events", "items", params={
            "start_time": str(int(_aware(start).timestamp())),
            "end_time": str(int(_aware(end).timestamp())), "page_size": _PAGE})
        out = [await self._event(session, cid, i)
               for i in items if i.get("status") != "cancelled"]
        return sorted(out, key=lambda e: e.start)

    async def create_event(self, scope: Scope, draft: EventDraft) -> ExternalEvent:
        """新建；参与人不全是主人 → ``OutwardNotAllowed``，不发任何写请求。请求体不带参与人。"""
        session = self._api.session(scope)
        grant = await session.grant()
        if not draft.organizer_is_owner or not _only_owner(draft.attendees, grant.owner_ids):
            raise OutwardNotAllowed("第一版只建主人一个人的日程")
        cid = await self._calendar_id(session)
        body = {"summary": draft.title, "attendee_ability": "none",
                "free_busy_status": "busy" if draft.busy else "free",
                **_time_body(draft.start, draft.end, draft.all_day, draft.timezone)}
        if draft.notes is not None:
            body["description"] = draft.notes
        params = (None if draft.client_id is None
                  else {"idempotency_key": idempotency_key_for(draft.client_id)})
        data = await session.request("POST", f"/calendar/v4/calendars/{cid}/events",
                                     write=True, params=params, body=body)
        return parse_written(lambda: event_from_feishu(
            data["event"], source_id=self.source_id, calendar_id=cid, attendees=()))

    async def get_event(self, scope: Scope, external_id: str) -> ExternalEvent | None:
        """取一条；找不到或已取消返回 None。"""
        session = self._api.session(scope)
        cid = await self._calendar_id(session)
        eid = quote(external_id, safe="")
        try:
            item = (await session.request("GET", f"/calendar/v4/calendars/{cid}/events/{eid}")
                    )["event"]
            if item.get("status") == "cancelled":
                return None
            return await self._event(session, cid, item)
        except NotFoundError:
            # 读日程或读参与人时对方说没有（读的间隙被删了）：都当没有
            return None

    async def _owned(self, session: FeishuSession,
                     external_id: str) -> tuple[str, str, tuple[str, ...], dict[str, Any]]:
        """先读回这条，确认是主人组织、参与人只有主人；返回主日历 id、路径、参与人与读回的原样。"""
        grant = await session.grant()
        cid = await self._calendar_id(session)
        eid = quote(external_id, safe="")
        path = f"/calendar/v4/calendars/{cid}/events/{eid}"
        item = (await session.request("GET", path))["event"]
        attendees = await self._attendees(session, cid, eid)
        if item.get("organizer_calendar_id") != cid or not _only_owner(attendees,
                                                                       grant.owner_ids):
            raise OutwardNotAllowed("这条日程有别人参与或不是主人组织的，要主人自己来")
        return cid, path, attendees, item

    async def update_event(self, scope: Scope, external_id: str,
                           patch: EventPatch) -> ExternalEvent:
        """改；只改主人一个人的日程，补丁里带非主人参与人也拒。"""
        check_patch_times(patch.start, patch.end, patch.all_day, patch.timezone)
        session = self._api.session(scope)
        grant = await session.grant()
        if patch.attendees is not None and not _only_owner(patch.attendees, grant.owner_ids):
            raise OutwardNotAllowed("第一版不替主人把别人加进日程")
        cid, path, attendees, item = await self._owned(session, external_id)
        body: dict[str, Any] = {}
        if patch.title is not None:
            body["summary"] = patch.title
        if patch.busy is not None:
            body["free_busy_status"] = "busy" if patch.busy else "free"
        if patch.notes is not None:
            body["description"] = patch.notes
        if patch.start is not None and patch.end is not None:
            body.update(_patched_times(patch.start, patch.end, patch, item))
        data = await session.request("PATCH", path, write=True, params=_NO_NOTIFY, body=body)
        return parse_written(lambda: event_from_feishu(
            data["event"], source_id=self.source_id, calendar_id=cid, attendees=attendees))

    async def delete_event(self, scope: Scope, external_id: str) -> None:
        """删；只删主人一个人的日程。"""
        session = self._api.session(scope)
        _, path, _, _ = await self._owned(session, external_id)
        await session.request("DELETE", path, write=True, params=_NO_NOTIFY)
