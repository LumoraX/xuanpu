"""读侧补字段（N1 稿第 5.6 节）：两家日程映射填 ``my_response`` 与 ``organizer``。"""

from __future__ import annotations

from typing import Any

import pytest

from plugins.connections.feishu.mapping import event_from_feishu
from plugins.connections.google.mapping import event_from_google

TIMES = {"start": {"dateTime": "2026-12-05T10:00:00+08:00"},
         "end": {"dateTime": "2026-12-05T11:00:00+08:00"}}
FEISHU_TIMES = {"start_time": {"timestamp": "1765000000"}, "end_time": {"timestamp": "1765003600"}}


def _google(organizer: dict[str, Any], attendees: list[dict[str, Any]]) -> Any:
    """一条 Google 日程映射出来。"""
    return event_from_google({"id": "e1", **TIMES, "organizer": organizer,
                              "attendees": attendees},
                             source_id="google.calendar", owner_ids=("me@x.com",))


@pytest.mark.parametrize(("status", "expected"), [
    ("needsAction", "needs_action"), ("accepted", "accepted"), ("declined", "declined"),
    ("tentative", "tentative")])
def test_google_my_response_from_self(status: str, expected: str) -> None:
    """``self: true`` 那一项的 ``responseStatus``；组织者是别人时 ``organizer`` 是他的邮箱。"""
    ev = _google({"email": "zhou@example.com"},
                 [{"email": "zhou@example.com", "responseStatus": "accepted"},
                  {"email": "me@x.com", "self": True, "responseStatus": status}])
    assert ev.my_response == expected
    assert ev.organizer == "zhou@example.com" and not ev.organizer_is_owner


def test_google_owner_organized_and_not_invited() -> None:
    """主人自己组织的 ``organizer`` 为 None；主人不在参与人里 ``my_response`` 为 None。"""
    mine = _google({"email": "me@x.com", "self": True}, [])
    assert (mine.organizer, mine.my_response) == (None, None)
    other = _google({"email": "zhou@example.com"}, [{"email": "li@example.com"}])
    assert other.my_response is None


def _feishu(item: dict[str, Any], attendees: list[dict[str, Any]]) -> Any:
    """一条飞书日程映射出来（主日历 cal_me，主人 open_id ou_me）。"""
    return event_from_feishu({"event_id": "ev1", **FEISHU_TIMES, **item}, source_id="feishu.calendar",
                             calendar_id="cal_me", attendees=(), attendee_items=attendees,
                             owner_ids=("ou_me",))


@pytest.mark.parametrize(("rsvp", "expected"), [
    ("needs_action", "needs_action"), ("accept", "accepted"), ("decline", "declined"),
    ("tentative", "tentative"), ("removed", None)])
def test_feishu_my_response_from_owner_attendee(rsvp: str, expected: str | None) -> None:
    """主人 open_id 那一项的 ``rsvp_status``；组织者取 ``event_organizer.user_id``。"""
    ev = _feishu({"organizer_calendar_id": "cal_zhou", "event_organizer": {"user_id": "ou_zhou"}},
                 [{"type": "user", "user_id": "ou_zhou", "rsvp_status": "accept",
                   "is_organizer": True},
                  {"type": "user", "user_id": "ou_me", "rsvp_status": rsvp}])
    assert ev.my_response == expected
    assert ev.organizer == "ou_zhou"


def test_feishu_is_self_and_organizer_from_attendees() -> None:
    """``is_self`` 也认；没有 ``event_organizer`` 时取标了组织者的参与人；主人组织的为 None。"""
    ev = _feishu({"organizer_calendar_id": "cal_zhou"},
                 [{"type": "user", "user_id": "ou_zhou", "is_organizer": True},
                  {"type": "user", "user_id": "ou_x", "is_self": True,
                   "rsvp_status": "decline"}])
    assert (ev.my_response, ev.organizer) == ("declined", "ou_zhou")
    mine = _feishu({"organizer_calendar_id": "cal_me", "event_organizer": {"user_id": "ou_me"}},
                   [])
    assert (mine.organizer, mine.my_response) == (None, None)
