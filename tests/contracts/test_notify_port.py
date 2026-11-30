"""通知端口的契约测试（规范第 7.3 节）：假实现 ``RecordingNotifier``、``FakeTransactionalMail``。

时钟起点是 UTC 02:00，即上海时间 10:00（不在默认静默时段 22:00–08:00 里）。
"""

from __future__ import annotations

from datetime import UTC, datetime, time

import pytest

from server.kernel.notify.ports import Notification, NotifySettings
from tests.fakes.notify import FakeTransactionalMail, RecordingNotifier
from tests.fakes.owner import FakeOwnerProfiles
from tests.fakes.scheduler import FakeClock
from tests.fakes.scope import scope_for

A = scope_for("own_a")
B = scope_for("own_b")
HOUR = 3600.0


def note(kind: str = "concern", *, proactive: bool = True, ref: str | None = None,
         urgency: str = "interrupt") -> Notification:
    """造一条通知。"""
    return Notification(kind=kind, urgency=urgency, title="标题", body="正文",  # type: ignore[arg-type]
                        ref=ref, proactive=proactive)


@pytest.fixture
def clock() -> FakeClock:
    """上海时间 2026-12-01 10:00。"""
    return FakeClock(datetime(2026, 12, 1, 2, tzinfo=UTC))


@pytest.fixture
def notifier(clock: FakeClock) -> RecordingNotifier:
    """默认设置（8 点晨报、22–8 点静默、每天 3 条）的记录型通知。"""
    return RecordingNotifier(clock=clock, profiles=FakeOwnerProfiles())


async def test_notifier_daily_limit_excludes_brief(notifier: RecordingNotifier) -> None:
    """第 4 条主动非晨报 → deferred/daily_limit；晨报与 proactive=False 的不计数。"""
    assert (await notifier.notify(A, note("brief"))).status == "delivered"
    for _ in range(3):
        assert (await notifier.notify(A, note("concern"))).status == "delivered"
    assert await notifier.remaining_today(A) == 0
    fourth = await notifier.notify(A, note("concern"))
    assert (fourth.status, fourth.reason) == ("deferred", "daily_limit")
    assert (await notifier.notify(A, note("brief"))).status == "delivered"
    owned = await notifier.notify(A, note("result", proactive=False, ref="cm_1"))
    assert owned.status == "delivered"
    # 别的主人另算
    assert await notifier.remaining_today(B) == 3


async def test_kind_overrides_caller_proactive_flag(notifier: RecordingNotifier) -> None:
    """不信调用方：说自己不是主动的，但 kind 是 concern，或提醒没指向主人设的事，照样计数。"""
    await notifier.notify(A, note("concern", proactive=False))
    await notifier.notify(A, note("reminder", proactive=False, ref=None))
    assert await notifier.remaining_today(A) == 1
    await notifier.notify(A, note("reminder", proactive=False, ref="rem_1"))
    assert await notifier.remaining_today(A) == 1


async def test_quiet_hours_defer_by_owner_timezone(clock: FakeClock) -> None:
    """静默时段按主人时区算：上海 23:00 推迟，纽约同一刻（10:00）照常送达；推迟的不占名额。"""
    profiles = FakeOwnerProfiles()
    profiles.set("own_b", timezone="America/New_York")
    notifier = RecordingNotifier(clock=clock, profiles=profiles)
    await clock.advance(13 * HOUR)  # UTC 15:00：上海 23:00，纽约 10:00
    quiet = await notifier.notify(A, note("concern"))
    assert (quiet.status, quiet.reason) == ("deferred", "quiet_hours")
    brief = await notifier.notify(A, note("brief"))  # 晨报时刻是主人选的：静默时段里照常送达
    assert (brief.status, brief.reason) == ("delivered", "")
    assert await notifier.remaining_today(A) == 3
    assert (await notifier.notify(B, note("concern"))).status == "delivered"


async def test_quiet_hours_deliver_owner_commissioned(clock: FakeClock) -> None:
    """静默时段里，主人交代过的（带 ref 的回报、主人设的提醒）照常送达；冒充的照样推迟。"""
    notifier = RecordingNotifier(clock=clock)
    await clock.advance(13 * HOUR)  # 上海 23:00
    for kind, ref in (("reminder", "rem_1"), ("result", "cm_1"), ("decision", "dec_1"),
                      ("follow_up", "cm_2")):
        outcome = await notifier.notify(A, note(kind, proactive=False, ref=ref))
        assert outcome.status == "delivered", kind
    fake = await notifier.notify(A, note("reminder", proactive=False, ref=None))
    assert (fake.status, fake.reason) == ("deferred", "quiet_hours")


def test_notifier_requires_clock() -> None:
    """时钟必须注入：不偷偷用真实时间。"""
    with pytest.raises(TypeError):
        RecordingNotifier()  # type: ignore[call-arg]


async def test_daily_count_resets_on_owner_local_day(notifier: RecordingNotifier,
                                                     clock: FakeClock) -> None:
    """「今天」按主人本地日期算：过了本地午夜名额恢复。"""
    for _ in range(3):
        await notifier.notify(A, note("concern"))
    assert await notifier.remaining_today(A) == 0
    await clock.advance(24 * HOUR)
    assert await notifier.remaining_today(A) == 3


async def test_settings_and_records(notifier: RecordingNotifier) -> None:
    """设置可读；每一条（含被推迟的）都记下，通知号各不相同。"""
    settings = await notifier.settings(A)
    assert settings == NotifySettings(time(8), time(22), time(8), 3)
    first = await notifier.notify(A, note("concern"))
    second = await notifier.notify(A, note("result", proactive=False, ref="cm_1"))
    assert first.notification_id != second.notification_id
    assert [n.kind for _, n, _ in notifier.sent] == ["concern", "result"]
    assert notifier.delivered("own_a") == [n for _, n, _ in notifier.sent]


def test_settings_validate_and_quiet_window() -> None:
    """上限不能是负数；静默时段跨午夜。"""
    with pytest.raises(ValueError, match="负数"):
        NotifySettings(time(8), time(22), time(8), -1)
    settings = NotifySettings(time(8), time(22), time(8), 3)
    assert settings.in_quiet_hours(time(23)) and settings.in_quiet_hours(time(7, 59))
    assert not settings.in_quiet_hours(time(8)) and not settings.in_quiet_hours(time(21, 59))


async def test_transactional_mail_records_without_scope() -> None:
    """事务邮件不带作用域、不计数，只记下来；收件人要像邮箱。"""
    mail = FakeTransactionalMail()
    await mail.send("new@example.com", "验证邮箱", "点链接", purpose="verify_email")
    assert mail.sent[0].to == "new@example.com"
    assert mail.sent[0].purpose == "verify_email"
    with pytest.raises(ValueError, match="邮箱"):
        await mail.send("not-an-address", "x", "y", purpose="invite")
