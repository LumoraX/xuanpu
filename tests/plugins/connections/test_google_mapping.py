"""Google 响应到端口值类型的纯映射。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest

from plugins.connections.google.mapping import (
    contact_from_google,
    doc_observation,
    event_from_google,
    mail_observation,
    todo_from_google,
)
from server.kernel.scope import EXTERNAL_LABEL

OWNER = ("a@x.com",)
NOW = datetime(2026, 11, 30, tzinfo=UTC)


def test_event_datetime_keeps_offset() -> None:
    """``dateTime`` 按自带偏移解析，忙闲看 transparency。"""
    ev = event_from_google({
        "id": "e1", "summary": "会", "htmlLink": "https://c/e1", "transparency": "transparent",
        "start": {"dateTime": "2026-12-01T09:00:00+08:00"},
        "end": {"dateTime": "2026-12-01T10:00:00+08:00"},
        "organizer": {"email": "a@x.com", "self": True},
        "attendees": [{"email": "a@x.com", "self": True}]},
        source_id="google.calendar", owner_ids=OWNER)
    assert ev.start.utcoffset() == timedelta(hours=8)
    assert ev.start == datetime(2026, 12, 1, 1, tzinfo=UTC)
    assert not ev.all_day
    assert not ev.busy
    assert ev.organizer_is_owner
    assert ev.ref == "https://c/e1"
    assert ev.label == EXTERNAL_LABEL


def test_event_all_day_is_midnight_utc() -> None:
    """``date`` 是当天 00:00 UTC，``all_day=True``。"""
    ev = event_from_google({"id": "e2", "start": {"date": "2026-12-02"},
                            "end": {"date": "2026-12-03"}, "organizer": {"email": "w@x.com"}},
                           source_id="google.calendar", owner_ids=OWNER)
    assert ev.all_day
    assert ev.start == datetime(2026, 12, 2, tzinfo=UTC)
    assert ev.end == datetime(2026, 12, 3, tzinfo=timezone.utc)
    assert not ev.organizer_is_owner
    assert ev.title == ""


def test_event_naive_datetime_rejected() -> None:
    """既无偏移又无 timeZone 的时间不猜，直接报错。"""
    with pytest.raises(ValueError, match="时区"):
        event_from_google({"id": "e", "start": {"dateTime": "2026-12-01T09:00:00"},
                           "end": {"dateTime": "2026-12-01T10:00:00"}},
                          source_id="google.calendar", owner_ids=OWNER)


def test_todo_and_contact_mapping() -> None:
    """待办：completed 为 done、assignmentInfo 为派给别人；联系人取 resourceName。"""
    t = todo_from_google({"id": "t1", "title": "写", "status": "completed",
                          "due": "2026-12-01T00:00:00.000Z", "assignmentInfo": {}},
                         source_id="google.todo")
    assert t.done
    assert not t.assigned_to_owner_only
    assert t.due == datetime(2026, 12, 1, tzinfo=UTC)
    c = contact_from_google({"resourceName": "people/c1", "names": [{"displayName": "张三"}],
                             "emailAddresses": [{"value": "z@x.com"}],
                             "phoneNumbers": [{"value": "123"}],
                             "organizations": [{"name": "某公司"}]},
                            source_id="google.contact")
    assert (c.external_id, c.name, c.emails, c.phones, c.org) == (
        "people/c1", "张三", ("z@x.com",), ("123",), "某公司")


def test_observations() -> None:
    """邮件与文档的摘要与 ref。"""
    m = mail_observation({"id": "m1", "payload": {
        "mimeType": "text/plain", "headers": [{"name": "Subject", "value": "你好"}],
        "body": {"data": "5L2g5aW9"}}}, source_id="google.mail", fetched_at=NOW)
    assert m.summary == "你好 · 你好"
    assert m.ref == "https://mail.google.com/mail/u/0/#all/m1"
    d = doc_observation({"id": "f1", "name": "计划", "webViewLink": "https://d/f1",
                         "owners": [{"emailAddress": "o@x.com"}],
                         "modifiedTime": "2026-11-30T09:00:00.000Z"},
                        source_id="google.doc", fetched_at=NOW)
    assert d.summary == "计划 · o@x.com · 2026-11-30T09:00:00.000Z"
    assert d.ref == "https://d/f1"
