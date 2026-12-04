"""Google 日历的邀请（第二版 N1，实现 ``InviteSender`` 与 ``InviteResponder``）。

这是独立于 ``GoogleCalendar`` 的新路径：第一版「只建主人一个人的日程」的守卫原样不动。

- 发：``POST …/calendars/primary/events?sendUpdates=all``，事件 ``id`` 由幂等键 sha256 导出
  （同 ``event_id_for``），重发回 409 视为已发、读回原事件交回回执；署名写进说明末尾；
- 撤回：``DELETE …/events/{id}?sendUpdates=all``；已经删掉（410）视为撤回过了；
- 回复：读回原参与人列表，**只改** ``self: true`` 那一项的 ``responseStatus`` 与 ``comment``，
  ``PATCH …/events/{id}?sendUpdates=all``。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from plugins.connections._common.errors import parse_written
from plugins.connections._common.sending import (
    check_send_status,
    read_before_send,
    send_with_grant,
    with_signature,
)
from plugins.connections.google.calendar import EVENTS_URL, event_id_for
from plugins.connections.google.client import GoogleApi
from server.kernel.connectors.outbound import SendReceipt, SendRejected

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    import httpx

    from plugins.connections._common.grants import Grant, GrantSource
    from plugins.connections.google.client import GoogleSession
    from server.kernel.connectors.outbound import Invitation, InviteResponse
    from server.kernel.scope import Scope

NOTIFY = {"sendUpdates": "all"}
"""让 Google 给参与人发通知（邀请、撤回、回复都要对方知道）。"""


def _when(moment: datetime) -> dict[str, str]:
    """事件的 ``start``/``end``：带偏移的时间，时区是 IANA 名时一并写上。"""
    if moment.tzinfo is None:
        raise ValueError("邀请时间必须带时区")
    zone = getattr(moment.tzinfo, "key", None)
    return {"dateTime": moment.isoformat(), **({"timeZone": zone} if zone else {})}


def invite_body(invitation: Invitation, *, event_id: str) -> dict[str, Any]:
    """邀请的事件体：参与人带姓名与地址，署名写进说明末尾。"""
    body: dict[str, Any] = {
        "id": event_id, "summary": invitation.title,
        "description": with_signature(invitation.notes or "", invitation.signature,
                                      separator="\n\n"),
        "start": _when(invitation.start), "end": _when(invitation.end),
        "attendees": [{"email": a.address, "displayName": a.name}
                      for a in invitation.attendees]}
    if invitation.location:
        body["location"] = invitation.location
    return body


def answered_attendees(attendees: list[dict[str, Any]], response: str,
                       note: str | None) -> list[dict[str, Any]]:
    """参与人列表里只改 ``self: true`` 那一项；没有这一项（主人不在被邀请之列）抛 ``SendRejected``。"""
    out: list[dict[str, Any]] = []
    found = False
    for item in attendees:
        if item.get("self") is True:
            found = True
            item = {**item, "responseStatus": response}
            if note is not None:
                item["comment"] = note
        out.append(item)
    if not found:
        raise SendRejected("not_invited", retryable=False)
    return out


class GoogleInvites:
    """Google 日历的发邀请、撤回与回复。"""

    channel_id = "google.calendar_invite"

    def __init__(self, http: httpx.AsyncClient, grants: GrantSource, *,
                 clock: Callable[[], datetime]) -> None:
        """``http`` 带出口白名单，``grants`` 由宿主注入，``clock`` 给回执时间。"""
        self._api = GoogleApi(http, grants)
        self._http = http
        self._clock = clock

    def _receipt(self, external_id: str, ref: str) -> SendReceipt:
        """回执。"""
        return SendReceipt(channel_id=self.channel_id, external_id=external_id, ref=ref,
                           sent_at=self._clock())

    async def _write(self, session: GoogleSession, scope: Scope, method: str, url: str, *,
                     body: Any = None, ok: frozenset[int] = frozenset()) -> httpx.Response:
        """带通知写一次；``ok`` 里的状态码（409 去重、410 已删）不算拒绝、原样交回。"""

        async def call(current: Grant) -> httpx.Response:
            """用这份授权发出。"""
            resp = await self._http.request(
                method, url, params=NOTIFY, json=body,
                headers={"Authorization": f"Bearer {current.access_token}"})
            if resp.status_code not in ok:
                check_send_status(resp)
            return resp

        return await send_with_grant(session, scope, call)

    async def send(self, scope: Scope, invitation: Invitation, *,
                   idempotency_key: str) -> SendReceipt:
        """发一份邀请；同一个键重发回 409，读回原事件交回同样的回执。"""
        session = self._api.session(scope)
        event_id = event_id_for(idempotency_key)
        resp = await self._write(session, scope, "POST", EVENTS_URL,
                                 body=invite_body(invitation, event_id=event_id),
                                 ok=frozenset({409}))
        if resp.status_code == 409:
            item = (await read_before_send(session.request(
                "GET", f"{EVENTS_URL}/{event_id}"))).json()
            if item.get("status") == "cancelled":
                raise SendRejected("cancelled_before", retryable=False)
            return self._receipt(event_id, str(item.get("htmlLink", "")))
        link = parse_written(lambda: str(resp.json().get("htmlLink", "")))
        return self._receipt(event_id, link)

    async def cancel(self, scope: Scope, external_id: str, *,
                     idempotency_key: str) -> SendReceipt:
        """撤回一份已发的邀请（删事件并通知参与人）；已经删掉的算撤回过了。"""
        session = self._api.session(scope)
        await self._write(session, scope, "DELETE",
                          f"{EVENTS_URL}/{quote(external_id, safe='')}", ok=frozenset({410}))
        return self._receipt(external_id, "")

    async def respond(self, scope: Scope, response: InviteResponse, *,
                      idempotency_key: str) -> SendReceipt:
        """回一份别人的邀请：读回参与人，只改主人那一项，再带通知写回。"""
        session = self._api.session(scope)
        url = f"{EVENTS_URL}/{quote(response.event_external_id, safe='')}"
        item = (await read_before_send(session.request("GET", url))).json()
        if item.get("status") == "cancelled":
            raise SendRejected("not_found", retryable=False)
        attendees = answered_attendees(list(item.get("attendees", [])), response.response,
                                       response.note)
        resp = await self._write(session, scope, "PATCH", url, body={"attendees": attendees})
        link = parse_written(lambda: str(resp.json().get("htmlLink", "")))
        return self._receipt(response.event_external_id, link)
