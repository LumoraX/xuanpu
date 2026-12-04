"""飞书日历的邀请（第二版 N1，实现 ``InviteSender`` 与 ``InviteResponder``）。

这是独立于 ``FeishuCalendar`` 的新路径：第一版「只建主人一个人的日程」的守卫原样不动。

- 发：在主日历建事件（``idempotency_key`` 由幂等键 sha256 导出，重发由飞书去重），再加参与人
  （``need_notification=true``）；署名写进说明末尾；
- 撤回：``DELETE …/events/{id}?need_notification=true``；
- 回复：``POST …/events/{id}/reply``，体 ``{"rsvp_status": "accept"|"decline"|"tentative"}``；
  飞书的回复没有附言，``note`` 不发（依据在留痕里看得到，N1 稿第 7 节第 3 条）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from plugins.connections._common.errors import UncertainWriteFailed, parse_written
from plugins.connections._common.sending import (
    key_digest,
    read_before_send,
    send_with_grant,
    with_signature,
)
from plugins.connections.feishu.client import API, FeishuApi
from plugins.connections.feishu.send import check_feishu_send
from server.kernel.connectors.outbound import SendReceipt, SendRejected

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from datetime import datetime

    import httpx

    from plugins.connections._common.grants import Grant, GrantSource
    from plugins.connections.feishu.client import FeishuSession
    from server.kernel.connectors.outbound import Invitation, InviteResponse, Recipient
    from server.kernel.scope import Scope

RSVP: Mapping[str, str] = {"accepted": "accept", "declined": "decline", "tentative": "tentative"}
"""玄圃的回应到飞书的 ``rsvp_status``。"""


def _when(moment: datetime) -> dict[str, str]:
    """事件的 ``start_time``/``end_time``：秒级时间戳，时区是 IANA 名时写上，否则 UTC。"""
    if moment.tzinfo is None:
        raise ValueError("邀请时间必须带时区")
    return {"timestamp": str(int(moment.timestamp())),
            "timezone": getattr(moment.tzinfo, "key", "UTC")}


def attendee_of(person: Recipient) -> dict[str, Any]:
    """收件人转飞书参与人：``ou_`` 开头是飞书用户，其余当外部邮箱。"""
    if person.address.startswith("ou_"):
        return {"type": "user", "user_id": person.address}
    return {"type": "third_party", "third_party_email": person.address}


def event_body(invitation: Invitation) -> dict[str, Any]:
    """邀请的事件体（不带参与人，参与人另加）；署名写进说明末尾。"""
    body: dict[str, Any] = {
        "summary": invitation.title,
        "description": with_signature(invitation.notes or "", invitation.signature,
                                      separator="\n\n"),
        "start_time": _when(invitation.start), "end_time": _when(invitation.end),
        "free_busy_status": "busy", "attendee_ability": "can_see_others"}
    if invitation.location:
        body["location"] = {"name": invitation.location}
    return body


class FeishuInvites:
    """飞书日历的发邀请、撤回与回复。"""

    channel_id = "feishu.calendar_invite"

    def __init__(self, http: httpx.AsyncClient, grants: GrantSource, *,
                 clock: Callable[[], datetime]) -> None:
        """``http`` 带出口白名单，``grants`` 由宿主注入，``clock`` 给回执时间。"""
        self._api = FeishuApi(http, grants)
        self._http = http
        self._clock = clock

    async def _calendar_id(self, session: FeishuSession) -> str:
        """主日历的 id；读不到算确定没发。"""
        data = await read_before_send(session.request("POST", "/calendar/v4/calendars/primary"))
        try:
            return str(data["calendars"][0]["calendar"]["calendar_id"])
        except (KeyError, IndexError, TypeError) as exc:
            raise SendRejected("no_primary_calendar", retryable=False) from exc

    async def _write(self, session: FeishuSession, scope: Scope, method: str, path: str, *,
                     params: Mapping[str, str] | None = None,
                     body: dict[str, Any] | None = None) -> dict[str, Any]:
        """带用户令牌写一次，交回 ``data``。"""

        async def call(current: Grant) -> dict[str, Any]:
            """用这份授权发出。"""
            resp = await self._http.request(
                method, f"{API}{path}", params=dict(params) if params else None, json=body,
                headers={"Authorization": f"Bearer {current.access_token}"})
            data = check_feishu_send(resp)
            if data is None:  # 没有要按成功收下的错误码，到不了这里
                raise UncertainWriteFailed(False, "飞书的响应格式不对，结果不明")
            return data

        return await send_with_grant(session, scope, call)

    def _receipt(self, external_id: str, ref: str) -> SendReceipt:
        """回执。"""
        return SendReceipt(channel_id=self.channel_id, external_id=external_id, ref=ref,
                           sent_at=self._clock())

    async def send(self, scope: Scope, invitation: Invitation, *,
                   idempotency_key: str) -> SendReceipt:
        """建事件（飞书按 ``idempotency_key`` 去重）再加参与人并通知。"""
        session = self._api.session(scope)
        cid = quote(await self._calendar_id(session), safe="")
        data = await self._write(session, scope, "POST", f"/calendar/v4/calendars/{cid}/events",
                                 params={"idempotency_key": key_digest(idempotency_key)},
                                 body=event_body(invitation))
        event = parse_written(lambda: dict(data["event"]))
        event_id = parse_written(lambda: str(event["event_id"]))
        await self._write(
            session, scope, "POST",
            f"/calendar/v4/calendars/{cid}/events/{quote(event_id, safe='')}/attendees",
            params={"user_id_type": "open_id"},
            body={"attendees": [attendee_of(a) for a in invitation.attendees],
                  "need_notification": True})
        return self._receipt(event_id, str(event.get("app_link", "")))

    async def cancel(self, scope: Scope, external_id: str, *,
                     idempotency_key: str) -> SendReceipt:
        """撤回一份已发的邀请（删事件并通知参与人）。"""
        session = self._api.session(scope)
        cid = quote(await self._calendar_id(session), safe="")
        await self._write(session, scope, "DELETE",
                          f"/calendar/v4/calendars/{cid}/events/{quote(external_id, safe='')}",
                          params={"need_notification": "true"})
        return self._receipt(external_id, "")

    async def respond(self, scope: Scope, response: InviteResponse, *,
                      idempotency_key: str) -> SendReceipt:
        """回一份别人的邀请：接受、拒绝或待定。"""
        session = self._api.session(scope)
        cid = quote(await self._calendar_id(session), safe="")
        eid = quote(response.event_external_id, safe="")
        await self._write(session, scope, "POST",
                          f"/calendar/v4/calendars/{cid}/events/{eid}/reply",
                          body={"rsvp_status": RSVP[response.response]})
        return self._receipt(response.event_external_id, "")
