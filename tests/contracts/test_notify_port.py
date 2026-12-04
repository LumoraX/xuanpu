"""通知端口的契约测试（规范第 7.3 节）：假实现 ``RecordingNotifier`` 跑 ``NotifierContract``，
另测假实现自己的记录、``NotifySettings`` 的规则与 ``FakeTransactionalMail``。
"""

from __future__ import annotations

from datetime import time
from typing import TYPE_CHECKING

import pytest

from server.kernel.notify.ports import NotifySettings
from tests.contracts.notify_suite import START, NotifierContract, note
from tests.fakes.notify import FakeTransactionalMail, RecordingNotifier
from tests.fakes.scheduler import FakeClock
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from server.kernel.notify.ports import Notifier
    from server.kernel.owner.ports import OwnerProfiles

A = scope_for("own_a")


class TestRecordingNotifier(NotifierContract):
    """``RecordingNotifier`` 过通知契约。"""

    def make_notifier(self, clock: FakeClock, profiles: OwnerProfiles) -> Notifier:
        """默认设置的记录型通知。"""
        return RecordingNotifier(clock=clock, profiles=profiles)


def test_notifier_requires_clock() -> None:
    """时钟必须注入：不偷偷用真实时间。"""
    with pytest.raises(TypeError):
        RecordingNotifier()  # type: ignore[call-arg]


async def test_recording_notifier_keeps_every_record() -> None:
    """假实现记下每一条（含被推迟的），``delivered`` 只列送达的。"""
    notifier = RecordingNotifier(clock=FakeClock(START))
    await notifier.notify(A, note("concern"))
    await notifier.notify(A, note("result", proactive=False, ref="cm_1"))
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


def test_notification_merge_defaults_true() -> None:
    """第二版的 ``merge`` 追加在末尾、缺省为真：第一版的调用方不传，照旧合并（契约稿第 9.4 节）。"""
    assert note().merge is True


def test_settings_push_enabled_default_true() -> None:
    """第二版的 ``push_enabled`` 追加在末尾、缺省为真；第一版的四个位置参数照旧可用。"""
    assert NotifySettings(time(8), time(22), time(8), 3).push_enabled is True
