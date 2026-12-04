"""飞书响应到端口值类型的纯映射（不碰网络、不读时钟）。"""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal
from zoneinfo import ZoneInfo

from plugins.connections._common.errors import SourceUnavailable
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
MESSAGE_LIMIT = 200
"""消息文本进摘要的上限。"""

_TYPE_NAMES = {"image": "图片", "file": "文件", "audio": "语音", "media": "视频",
               "sticker": "表情", "post": "富文本", "interactive": "卡片",
               "share_chat": "群名片", "share_user": "个人名片", "system": "系统消息"}


def from_seconds(value: str | int) -> datetime:
    """秒级时间戳（日历用）到带时区时间。"""
    return datetime.fromtimestamp(int(value), UTC)


def from_millis(value: str | int) -> datetime:
    """毫秒级时间戳（任务、消息、邮件用）到带时区时间。"""
    return datetime.fromtimestamp(int(value) / 1000, UTC)


def _when(part: Json) -> tuple[datetime, bool]:
    """解析日程的 ``start_time``/``end_time``：``date`` 是当天 00:00 UTC（全天），``timestamp`` 是秒。"""
    if part.get("date"):
        return datetime.fromisoformat(part["date"]).replace(tzinfo=UTC), True
    moment = from_seconds(part["timestamp"])
    zone = part.get("timezone")
    return (moment.astimezone(ZoneInfo(zone)) if zone else moment), False


RSVP: dict[str, MyResponse] = {
    "needs_action": "needs_action", "accept": "accepted", "decline": "declined",
    "tentative": "tentative"}
"""飞书参与人的 ``rsvp_status`` 到 ``ExternalEvent.my_response``；``removed`` 等没有对应。"""


def my_response_of(items: Sequence[Json], owner_ids: Sequence[str]) -> MyResponse | None:
    """主人（``is_self`` 或 ``user_id`` 是主人的 open_id）那一项参与人的回应；不在参与人里为 None。"""
    owners = set(owner_ids)
    for a in items:
        if a.get("is_self") is True or (a.get("type") == "user"
                                         and a.get("user_id") in owners):
            return RSVP.get(str(a.get("rsvp_status", "")))
    return None


def organizer_of(item: Json, items: Sequence[Json]) -> str | None:
    """组织者的 open_id：日程的 ``event_organizer.user_id``，没给时取参与人里标了组织者的那一项。"""
    found = (item.get("event_organizer") or {}).get("user_id")
    if found:
        return str(found)
    for a in items:
        if a.get("is_organizer") is True and a.get("user_id"):
            return str(a["user_id"])
    return None


def event_from_feishu(item: Json, *, source_id: str, calendar_id: str,
                      attendees: Sequence[str], attendee_items: Sequence[Json] = (),
                      owner_ids: Sequence[str] = ()) -> ExternalEvent:
    """飞书的 event 到 ``ExternalEvent``；组织者日历就是主日历才算主人组织的。

    第二版补两个字段（N1 稿第 5.6 节）：``my_response`` 取主人那一项参与人的 ``rsvp_status``；
    ``organizer`` 是别人组织时组织者的 open_id（主人自己组织的为 None）。
    """
    start, all_day = _when(item["start_time"])
    end, _ = _when(item["end_time"])
    is_owner = item.get("organizer_calendar_id") == calendar_id
    return ExternalEvent(
        source_id=source_id, external_id=item["event_id"], title=item.get("summary", ""),
        start=start, end=end, all_day=all_day, attendees=tuple(attendees),
        organizer_is_owner=is_owner,
        busy=item.get("free_busy_status", "busy") != "free",
        ref=item.get("app_link", ""), label=EXTERNAL_LABEL,
        my_response=my_response_of(attendee_items, owner_ids),
        organizer=None if is_owner else organizer_of(item, attendee_items))


def attendee_ids(items: Sequence[Json]) -> tuple[str, ...]:
    """参与人列表到标识：用户用 open_id，外部邮箱用邮箱，其余（会议室、群）用 ``attendee_id``。"""
    out: list[str] = []
    for a in items:
        kind = a.get("type")
        if kind == "user":
            out.append(str(a.get("user_id") or a.get("attendee_id", "")))
        elif kind == "third_party":
            out.append(str(a.get("third_party_email") or a.get("attendee_id", "")))
        else:
            out.append(str(a.get("attendee_id") or kind or "?"))
    return tuple(out)


def todo_from_feishu(item: Json, *, source_id: str, owner_ids: Sequence[str]) -> ExternalTodo:
    """任务 v2 的 task 到 ``ExternalTodo``；成员都是主人才算只派给主人。"""
    owners = {o.lower() for o in owner_ids}
    due = item.get("due") or {}
    done_at = item.get("completed_at")
    members = item.get("members") or []
    return ExternalTodo(
        source_id=source_id, external_id=item["guid"], title=item.get("summary", ""),
        due=from_millis(due["timestamp"]) if due.get("timestamp") else None,
        done=bool(done_at) and str(done_at) != "0",
        assigned_to_owner_only=all(str(m.get("id", "")).lower() in owners for m in members),
        ref=item.get("url", ""), label=EXTERNAL_LABEL)


def contact_from_feishu(item: Json, *, source_id: str) -> Contact:
    """通讯录的 user 到 ``Contact``；搜索接口给的字段少，缺的就是空。"""
    emails = tuple(e for e in (item.get("email"), item.get("enterprise_email")) if e)
    open_id = item["open_id"]
    return Contact(
        source_id=source_id, external_id=open_id,
        name=item.get("name") or (emails[0] if emails else ""), emails=emails,
        phones=(item["mobile"],) if item.get("mobile") else (), org=None,
        ref=f"https://applink.feishu.cn/client/chat/open?openId={open_id}",
        label=EXTERNAL_LABEL)


def _plain_text(message: Json) -> str:
    """邮件的纯文本正文（base64url 编码）；没有返回空串。"""
    data = message.get("body_plain_text")
    if not data:
        return ""
    raw = base64.urlsafe_b64decode(str(data) + "=" * (-len(str(data)) % 4))
    return raw.decode("utf-8", errors="replace")


def mail_observation(item: Json, *, source_id: str, fetched_at: datetime) -> Observation:
    """一封邮件的摘要：发件人、主题、时间、正文前段；原文不进结果。"""
    sender = item.get("head_from") or {}
    when = from_millis(item["internal_date"]).isoformat() if item.get("internal_date") else None
    summary = join_summary(
        clip(f"{sender.get('name', '')} <{sender.get('mail_address', '')}>", 80),
        clip(item.get("subject", ""), 120), when, clip(_plain_text(item), BODY_LIMIT))
    return Observation(
        source=source_id, external_id=item["message_id"], kind="mail", summary=summary,
        ref=f"https://applink.feishu.cn/client/mail/open?messageId={item['message_id']}",
        fetched_at=fetched_at, label=EXTERNAL_LABEL)


def doc_observation(item: Json, *, source_id: str, fetched_at: datetime) -> Observation:
    """一篇云文档的摘要：标题、所有者、修改时间（元信息才有）；``ref`` 是网页链接。"""
    kind = item.get("docs_type") or item.get("doc_type")
    token = item.get("docs_token") or item.get("doc_token")
    modified = item.get("latest_modify_time")
    return Observation(
        source=source_id, external_id=f"{kind}:{token}", kind="doc",
        summary=join_summary(clip(item.get("title", ""), 200), item.get("owner_id"),
                             from_seconds(modified).isoformat() if modified else None),
        ref=item.get("url") or f"https://www.feishu.cn/{kind}/{token}",
        fetched_at=fetched_at, label=EXTERNAL_LABEL)


def message_text(item: Json) -> str:
    """消息的文本：文本类取 ``text``；其它类型写类型名，如「[图片]」。"""
    kind = item.get("msg_type", "")
    if kind != "text":
        return f"[{_TYPE_NAMES.get(kind, kind or '消息')}]"
    try:
        return str(json.loads(item["body"]["content"])["text"])
    except (KeyError, TypeError, ValueError) as exc:
        raise SourceUnavailable("飞书的消息内容格式不对", retryable=False) from exc


def message_observation(item: Json, *, source_id: str, chat_name: str,
                        fetched_at: datetime) -> Observation:
    """一条消息的摘要：会话名、发送人、时间、文本前 200 字。"""
    sender = (item.get("sender") or {}).get("id", "")
    summary = join_summary(
        clip(chat_name, 60), sender, from_millis(item["create_time"]).isoformat(),
        clip(message_text(item), MESSAGE_LIMIT))
    return Observation(
        source=source_id, external_id=item["message_id"], kind="message", summary=summary,
        ref=f"https://applink.feishu.cn/client/message/open?messageId={item['message_id']}",
        fetched_at=fetched_at, label=EXTERNAL_LABEL)
