"""Google 响应到端口值类型的纯映射（不碰网络、不读时钟）。"""

from __future__ import annotations

import base64
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal
from zoneinfo import ZoneInfo

from plugins.connections._common.text import clip, join_summary
from server.kernel.connectors.sources import (
    Contact,
    ExternalEvent,
    ExternalTodo,
    Observation,
)
from server.kernel.scope import EXTERNAL_LABEL

if TYPE_CHECKING:
    from collections.abc import Sequence

Json = dict[str, Any]
MyResponse = Literal["needs_action", "accepted", "declined", "tentative"]

BODY_LIMIT = 299
"""摘要里正文的上限；加上截断的「…」后不超过 300 个字符。"""


def _when(part: Json) -> tuple[datetime, bool]:
    """解析 Google 的 ``start``/``end``：``date`` 是当天 00:00 UTC（全天），``dateTime`` 带偏移。"""
    if "date" in part:
        return datetime.fromisoformat(part["date"]).replace(tzinfo=UTC), True
    moment = datetime.fromisoformat(part["dateTime"])
    if moment.tzinfo is None:
        # 没有偏移就必须有 timeZone；两者都没有说明数据不对，不猜
        zone = part.get("timeZone")
        if not zone:
            raise ValueError(f"日程时间既无偏移也无时区：{part['dateTime']}")
        moment = moment.replace(tzinfo=ZoneInfo(zone))
    return moment, False


RESPONSES: dict[str, MyResponse] = {
    "needsAction": "needs_action", "accepted": "accepted", "declined": "declined",
    "tentative": "tentative"}
"""Google 参与人的 ``responseStatus`` 到 ``ExternalEvent.my_response``。"""


def my_response_of(item: Json, owners: set[str]) -> MyResponse | None:
    """主人（``self: true`` 或邮箱在主人身份里）那一项参与人的回应；不在参与人里为 None。"""
    for attendee in item.get("attendees", []):
        if attendee.get("self") is True or str(attendee.get("email", "")).lower() in owners:
            return RESPONSES.get(str(attendee.get("responseStatus", "")))
    return None


def event_from_google(item: Json, *, source_id: str, owner_ids: Sequence[str]) -> ExternalEvent:
    """Google 的 event 到 ``ExternalEvent``；``organizer.self`` 或邮箱在 ``owner_ids`` 里即主人。

    第二版补两个字段（N1 稿第 5.6 节）：``my_response`` 取主人那一项参与人的 ``responseStatus``；
    ``organizer`` 是别人组织时的组织者邮箱（主人自己组织的为 None）。
    """
    owners = {o.lower() for o in owner_ids}
    start, all_day = _when(item["start"])
    end, _ = _when(item["end"])
    organizer = item.get("organizer", {})
    is_owner = bool(organizer.get("self")) or str(organizer.get("email", "")).lower() in owners
    organizer_email = organizer.get("email")
    return ExternalEvent(
        source_id=source_id, external_id=item["id"], title=item.get("summary", ""),
        start=start, end=end, all_day=all_day,
        attendees=tuple(a["email"] for a in item.get("attendees", []) if "email" in a),
        organizer_is_owner=is_owner, busy=item.get("transparency", "opaque") != "transparent",
        ref=item.get("htmlLink", ""), label=EXTERNAL_LABEL,
        my_response=my_response_of(item, owners),
        organizer=None if is_owner or not organizer_email else str(organizer_email))


def todo_from_google(item: Json, *, source_id: str) -> ExternalTodo:
    """Google Tasks 的 task 到 ``ExternalTodo``；有 ``assignmentInfo`` 的是别人派的。"""
    due = item.get("due")
    return ExternalTodo(
        source_id=source_id, external_id=item["id"], title=item.get("title", ""),
        due=datetime.fromisoformat(due) if due else None,
        done=item.get("status") == "completed",
        assigned_to_owner_only="assignmentInfo" not in item,
        ref=item.get("webViewLink") or item.get("selfLink", ""), label=EXTERNAL_LABEL)


def contact_from_google(item: Json, *, source_id: str) -> Contact:
    """People 的 person 到 ``Contact``；``external_id`` 是 ``resourceName``。"""
    emails = tuple(e["value"] for e in item.get("emailAddresses", []) if "value" in e)
    names = item.get("names", [])
    orgs = item.get("organizations", [])
    rid = item["resourceName"]
    return Contact(
        source_id=source_id, external_id=rid,
        name=names[0].get("displayName", "") if names else (emails[0] if emails else ""),
        emails=emails,
        phones=tuple(p["value"] for p in item.get("phoneNumbers", []) if "value" in p),
        org=orgs[0].get("name") if orgs else None,
        ref=f"https://contacts.google.com/person/{rid.removeprefix('people/')}",
        label=EXTERNAL_LABEL)


def _plain_text(payload: Json) -> str:
    """在 Gmail 的 payload 树里找第一段 text/plain 并解码（base64url）；没有返回空串。"""
    data = payload.get("body", {}).get("data")
    if payload.get("mimeType") == "text/plain" and data:
        raw = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))
        return raw.decode("utf-8", errors="replace")
    for part in payload.get("parts", []):
        found = _plain_text(part)
        if found:
            return found
    return ""


def mail_observation(item: Json, *, source_id: str, fetched_at: datetime) -> Observation:
    """一封邮件的摘要：发件人、主题、时间、正文前段；原文不进结果。"""
    payload = item.get("payload", {})
    headers = {h["name"].lower(): h["value"] for h in payload.get("headers", [])}
    summary = join_summary(
        clip(headers.get("from", ""), 80), clip(headers.get("subject", ""), 120),
        headers.get("date"), clip(_plain_text(payload), BODY_LIMIT))
    return Observation(
        source=source_id, external_id=item["id"], kind="mail", summary=summary,
        ref=f"https://mail.google.com/mail/u/0/#all/{item['id']}", fetched_at=fetched_at,
        label=EXTERNAL_LABEL)


def doc_observation(item: Json, *, source_id: str, fetched_at: datetime) -> Observation:
    """一个云端硬盘文件的摘要：标题、所有者、修改时间；``ref`` 是网页链接。"""
    owners = item.get("owners", [])
    owner = (owners[0].get("displayName") or owners[0].get("emailAddress")) if owners else None
    return Observation(
        source=source_id, external_id=item["id"], kind="doc",
        summary=join_summary(clip(item.get("name", ""), 200), owner, item.get("modifiedTime")),
        ref=item.get("webViewLink", ""), fetched_at=fetched_at, label=EXTERNAL_LABEL)
