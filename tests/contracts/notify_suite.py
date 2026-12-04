"""``Notifier`` 的契约（规范第 7.3 节）：假实现 ``RecordingNotifier`` 与 L11 的真实现都过同一套。

用法：继承 ``NotifierContract``，实现 ``make_notifier(clock, profiles)``：用给定的假时钟
（``clock.now`` 是当前时间）与主人资料（取时区）造一个默认设置（8 点晨报、22–8 点静默、每天 3 条）
的通知线。时钟起点是 UTC 02:00，即上海时间 10:00（不在静默时段里）。
本模块不以 ``test_`` 开头、基类不以 ``Test`` 开头，pytest 不会单独收集它。

第 3 波（契约稿第 9.4、11.1 节，开工前收口 C19）：新用例写在混入类 ``NotifierV2Contract`` 里，
基类不动（L11 的真实现已继承它）。混入类沿用 ``make_notifier``，另加钩子
``merged_events(notifier, scope)``；本线没有能跑它的实现（``RecordingNotifier`` 不做合并），
由 N6 在 ``tests/contracts/test_notify_l11.py`` 混入。
"""

from __future__ import annotations

from datetime import UTC, datetime, time
from typing import TYPE_CHECKING

import pytest

from server.kernel.notify.ports import Notification, NotifySettings
from tests.fakes.owner import FakeOwnerProfiles
from tests.fakes.scheduler import FakeClock
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from server.kernel.notify.ports import Notifier
    from server.kernel.owner.ports import OwnerProfiles
    from server.kernel.scope import Scope

A = scope_for("own_a")
B = scope_for("own_b")
HOUR = 3600.0
START = datetime(2026, 12, 1, 2, tzinfo=UTC)
"""上海时间 2026-12-01 10:00。"""


def note(kind: str = "concern", *, proactive: bool = True, ref: str | None = None,
         urgency: str = "interrupt", merge: bool | None = None) -> Notification:
    """造一条通知；``merge`` 不给时不传，走字段缺省值（第一版的写法）。"""
    extra = {} if merge is None else {"merge": merge}
    return Notification(kind=kind, urgency=urgency, title="标题", body="正文",  # type: ignore[arg-type]
                        ref=ref, proactive=proactive, **extra)


class NotifierContract:
    """``Notifier`` 的契约用例。"""

    def make_notifier(self, clock: FakeClock, profiles: OwnerProfiles) -> Notifier:
        """造一个默认设置的通知线。"""
        raise NotImplementedError

    @pytest.fixture(autouse=True)
    def _env(self) -> None:
        """每条用例一个时钟；主人 A 在上海，主人 B 在纽约。"""
        self.clock = FakeClock(START)
        profiles = FakeOwnerProfiles()
        profiles.set("own_b", timezone="America/New_York")
        self.notifier = self.make_notifier(self.clock, profiles)

    async def test_default_settings(self) -> None:
        """默认：8 点晨报、22–8 点静默、每天 3 条。"""
        assert await self.notifier.settings(A) == NotifySettings(time(8), time(22), time(8), 3)

    async def test_daily_limit_excludes_brief(self) -> None:
        """第 4 条主动非晨报 → deferred/daily_limit；晨报与主人交代过的不计数；别的主人另算。"""
        assert (await self.notifier.notify(A, note("brief"))).status == "delivered"
        for _ in range(3):
            assert (await self.notifier.notify(A, note("concern"))).status == "delivered"
        assert await self.notifier.remaining_today(A) == 0
        fourth = await self.notifier.notify(A, note("concern"))
        assert (fourth.status, fourth.reason) == ("deferred", "daily_limit")
        assert (await self.notifier.notify(A, note("brief"))).status == "delivered"
        owned = await self.notifier.notify(A, note("result", proactive=False, ref="cm_1"))
        assert owned.status == "delivered"
        assert await self.notifier.remaining_today(B) == 3

    async def test_kind_overrides_caller_proactive_flag(self) -> None:
        """不信调用方：说自己不是主动的，但 kind 是 concern，或提醒没带 ref，照样计数。"""
        await self.notifier.notify(A, note("concern", proactive=False))
        await self.notifier.notify(A, note("reminder", proactive=False, ref=None))
        assert await self.notifier.remaining_today(A) == 1
        await self.notifier.notify(A, note("reminder", proactive=False, ref="rem_1"))
        assert await self.notifier.remaining_today(A) == 1

    async def test_caller_proactive_true_counts(self) -> None:
        """调用方说主动就照算：带 ref 的回报标了 proactive=True 也占名额。"""
        await self.notifier.notify(A, note("result", proactive=True, ref="cm_1"))
        assert await self.notifier.remaining_today(A) == 2

    async def test_quiet_hours_defer_by_owner_timezone(self) -> None:
        """静默时段按主人时区：上海 23:00 推迟，纽约同一刻（10:00）照常送达；推迟的不占名额。"""
        await self.clock.advance(13 * HOUR)  # UTC 15:00：上海 23:00，纽约 10:00
        quiet = await self.notifier.notify(A, note("concern"))
        assert (quiet.status, quiet.reason) == ("deferred", "quiet_hours")
        brief = await self.notifier.notify(A, note("brief"))  # 晨报时刻是主人选的：照常送达
        assert (brief.status, brief.reason) == ("delivered", "")
        assert await self.notifier.remaining_today(A) == 3
        assert (await self.notifier.notify(B, note("concern"))).status == "delivered"

    async def test_quiet_hours_deliver_owner_commissioned(self) -> None:
        """静默时段里，主人交代过的四种（带 ref）照常送达；冒充的照样推迟。"""
        await self.clock.advance(13 * HOUR)  # 上海 23:00
        for kind, ref in (("reminder", "rem_1"), ("result", "cm_1"), ("decision", "dec_1"),
                          ("follow_up", "cm_2")):
            outcome = await self.notifier.notify(A, note(kind, proactive=False, ref=ref))
            assert outcome.status == "delivered", kind
        fake = await self.notifier.notify(A, note("reminder", proactive=False, ref=None))
        assert (fake.status, fake.reason) == ("deferred", "quiet_hours")

    async def test_quiet_hours_checked_before_daily_limit(self) -> None:
        """名额用完后进了静默时段：主动的推迟理由是 quiet_hours，不是 daily_limit。"""
        for _ in range(3):
            await self.notifier.notify(A, note("concern"))
        await self.clock.advance(13 * HOUR)  # 同一天，上海 23:00
        late = await self.notifier.notify(A, note("concern"))
        assert (late.status, late.reason) == ("deferred", "quiet_hours")

    async def test_daily_count_resets_on_owner_local_day(self) -> None:
        """「今天」按主人本地日期算：过了本地午夜名额恢复。"""
        for _ in range(3):
            await self.notifier.notify(A, note("concern"))
        assert await self.notifier.remaining_today(A) == 0
        await self.clock.advance(24 * HOUR)
        assert await self.notifier.remaining_today(A) == 3

    async def test_notification_ids_unique(self) -> None:
        """每一条（含被推迟的）都有自己的通知号。"""
        first = await self.notifier.notify(A, note("concern"))
        second = await self.notifier.notify(A, note("result", proactive=False, ref="cm_1"))
        assert first.notification_id != second.notification_id


class NotifierV2Contract:
    """第 3 波的通知契约用例（混入类，与 ``NotifierContract`` 一起继承，沿用它的 ``_env``）。"""

    clock: FakeClock
    notifier: Notifier

    async def merged_events(self, notifier: Notifier, scope: Scope) -> int:
        """这位主人 ``notify.NotificationMerged`` 事件的条数。"""
        raise NotImplementedError

    async def test_push_enabled_default_true(self) -> None:
        """默认设置里推送是开的。"""
        assert (await self.notifier.settings(A)).push_enabled is True

    async def test_merge_false_not_merged_and_delivered(self) -> None:
        """同 ``(kind, ref)`` 的未读通知在时，第二条 ``merge=False`` 照常投递、不发合并事件。"""
        first = await self.notifier.notify(A, note("decision", proactive=False, ref="dec_1"))
        assert first.status == "delivered"
        second = await self.notifier.notify(
            A, note("decision", proactive=False, ref="dec_1", merge=False))
        assert second.status == "delivered"
        assert second.notification_id != first.notification_id
        assert await self.merged_events(self.notifier, A) == 0

    async def test_merge_default_true_unchanged(self) -> None:
        """第二条不带 ``merge``：照第一版并进未读的那条，合并事件 1 条。"""
        await self.notifier.notify(A, note("decision", proactive=False, ref="dec_1"))
        await self.notifier.notify(A, note("decision", proactive=False, ref="dec_1"))
        assert await self.merged_events(self.notifier, A) == 1
