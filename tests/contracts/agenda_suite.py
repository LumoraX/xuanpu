"""``AgendaApi`` 的契约（规范第 7.7 节）：假实现与 L4 的真实现都要过同一套。

用法：继承 ``AgendaContract``，实现

- ``make_agenda(profiles, clock)``：用给定的主人资料（取时区）与时钟（返回带时区的当前时间）造一个
  空的事务实现；
- ``seed_commitment(agenda, scope, commitment)``：放进一件到期承诺（真实现里它来自委托与记忆，
  协议里没有写入口）；
- ``stored_label(agenda, scope, ref)``：读回一条待办、日程或提醒存下时带的标签。

本模块不以 ``test_`` 开头、基类不以 ``Test`` 开头，pytest 不会单独收集它。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest

from server.contexts.agenda.api import CommitmentDue, Conflict
from server.kernel.errors import NotFoundError
from server.kernel.gate.ports import Origin
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL
from tests.fakes.owner import FakeOwnerProfiles
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from collections.abc import Callable

    from server.contexts.agenda.api import AgendaApi
    from server.kernel.owner.ports import OwnerProfiles
    from server.kernel.scope import Label, Scope

A = scope_for("own_a")
B = scope_for("own_b")
T0 = datetime(2026, 12, 1, 8, 30, tzinfo=UTC)
"""时钟停在这里：上海 16:30，纽约 03:30，两地都是 12-01。"""


class AgendaContract:
    """``AgendaApi`` 的契约用例。"""

    def make_agenda(self, profiles: OwnerProfiles,
                    clock: Callable[[], datetime]) -> AgendaApi:
        """造一个空的事务实现。"""
        raise NotImplementedError

    async def seed_commitment(self, agenda: AgendaApi, scope: Scope,
                              commitment: CommitmentDue) -> None:
        """放进一件到期承诺。"""
        raise NotImplementedError

    async def stored_label(self, agenda: AgendaApi, scope: Scope, ref: str) -> Label | None:
        """读回一条记录存下时带的标签；没有返回 None。"""
        raise NotImplementedError

    @pytest.fixture(autouse=True)
    def _env(self) -> None:
        """每条用例一个新实现：上海为默认时区，主人 B 在纽约。"""
        self.profiles = FakeOwnerProfiles(timezone="Asia/Shanghai")
        self.profiles.set("own_b", timezone="America/New_York")
        self.ag = self.make_agenda(self.profiles, lambda: T0)

    # ---- 撞车 ----

    async def test_conflicts_reports_tight(self) -> None:
        """8:30–8:50 与 9:00 间隔 10 分钟，阈值 30 分钟报 tight；阈值 5 分钟不报。"""
        first = await self.ag.create_event(A, "晨会", T0, T0 + timedelta(minutes=20))
        second = await self.ag.create_event(A, "评审", T0 + timedelta(minutes=30),
                                            T0 + timedelta(hours=1))
        lo, hi = T0 - timedelta(hours=1), T0 + timedelta(hours=3)
        assert await self.ag.conflicts(A, lo, hi) == [
            Conflict("tight", first.id, second.id, gap_minutes=10)]
        assert await self.ag.conflicts(A, lo, hi, tight_minutes=5) == []

    async def test_conflicts_sweeps_all_pairs(self) -> None:
        """长日程与后面每一条都比：A 9-12、B 9:30-10、C 10:30-11 报 A/B、A/C 重叠，B/C 间隔 30 不算紧。"""
        nine = datetime(2026, 12, 1, 9, tzinfo=UTC)
        # 故意乱序创建
        c = await self.ag.create_event(A, "C", nine + timedelta(minutes=90),
                                       nine + timedelta(hours=2))
        a = await self.ag.create_event(A, "A", nine, nine + timedelta(hours=3))
        b = await self.ag.create_event(A, "B", nine + timedelta(minutes=30),
                                       nine + timedelta(hours=1))
        lo, hi = nine - timedelta(hours=1), nine + timedelta(hours=5)
        assert await self.ag.conflicts(A, lo, hi) == [
            Conflict("overlap", a.id, b.id, None), Conflict("overlap", a.id, c.id, None)]
        assert Conflict("tight", b.id, c.id, 30) in await self.ag.conflicts(
            A, lo, hi, tight_minutes=31)

    async def test_back_to_back_is_tight(self) -> None:
        """背靠背（间隔 0）算 tight，gap_minutes 为 0。"""
        one = await self.ag.create_event(A, "一", T0, T0 + timedelta(hours=1))
        two = await self.ag.create_event(A, "二", T0 + timedelta(hours=1), T0 + timedelta(hours=2))
        assert await self.ag.conflicts(A, T0, T0 + timedelta(hours=3)) == [
            Conflict("tight", one.id, two.id, 0)]

    async def test_gap_minutes_round_down(self) -> None:
        """间隔 9 分 59 秒记 9 分钟（向下取整）。"""
        one = await self.ag.create_event(A, "一", T0, T0 + timedelta(minutes=10))
        two = await self.ag.create_event(A, "二", T0 + timedelta(minutes=19, seconds=59),
                                         T0 + timedelta(minutes=40))
        assert await self.ag.conflicts(A, T0, T0 + timedelta(hours=1)) == [
            Conflict("tight", one.id, two.id, 9)]

    async def test_event_crossing_midnight(self) -> None:
        """跨午夜的日程在两天的区间里都出现，也能与次日早上的日程冲突。"""
        late = datetime(2026, 12, 1, 23, 30, tzinfo=UTC)
        night = await self.ag.create_event(A, "夜班", late, late + timedelta(hours=1))
        early = await self.ag.create_event(A, "早会", late + timedelta(minutes=45),
                                           late + timedelta(hours=2))
        day2 = datetime(2026, 12, 2, tzinfo=UTC)
        assert [e.id for e in await self.ag.list_events(A, day2, day2 + timedelta(days=1))] == [
            night.id, early.id]
        assert await self.ag.conflicts(A, day2, day2 + timedelta(days=1)) == [
            Conflict("overlap", night.id, early.id, None)]

    # ---- 今天 ----

    async def test_today_uses_owner_timezone(self) -> None:
        """today 按各主人自己的时区：同一时刻，北京已是 12-01 16:30，纽约还是 12-01 03:30。"""
        one = await self.ag.create_event(A, "甲", T0, T0 + timedelta(hours=1))
        two = await self.ag.create_event(A, "乙", T0 + timedelta(minutes=30),
                                         T0 + timedelta(hours=2))
        todo = await self.ag.create_todo(A, "交报告", due=T0)
        await self.seed_commitment(self.ag, A, CommitmentDue("c1", "回电话", T0, "老王"))
        rem = await self.ag.set_reminder(A, T0, "吃药", matter_id="m1")
        summary = await self.ag.today(A)
        assert summary.date.isoformat() == "2026-12-01" and summary.timezone == "Asia/Shanghai"
        assert summary.conflicts == (Conflict("overlap", one.id, two.id, None),)
        assert [t.id for t in summary.todos_due] == [todo.id]
        assert [c.id for c in summary.commitments_due] == ["c1"]
        assert summary.reminders == (rem,) and rem.status == "scheduled"
        other = await self.ag.today(B)
        assert other.timezone == "America/New_York" and other.date.isoformat() == "2026-12-01"
        assert other.events == ()
        assert (await self.ag.complete_todo(A, todo.id)).status == "done"

    # ---- 更新的 UNSET 与 None ----

    async def test_update_todo_unset_vs_none(self) -> None:
        """update_todo：UNSET 不动，None 清空可空字段。"""
        todo = await self.ag.create_todo(A, "写周报", due=T0, matter_id="m1")
        same = await self.ag.update_todo(A, todo.id, title="写月报")
        assert (same.title, same.due, same.matter_id) == ("写月报", T0, "m1")
        cleared = await self.ag.update_todo(A, todo.id, due=None)
        assert cleared.due is None and cleared.matter_id == "m1"
        no_matter = await self.ag.update_todo(A, todo.id, matter_id=None)
        assert (no_matter.title, no_matter.matter_id) == ("写月报", None)

    async def test_update_event_unset_keeps_fields(self) -> None:
        """update_event：只改给了的字段，其余不动；结束不晚于开始拒绝。"""
        event = await self.ag.create_event(A, "会", T0, T0 + timedelta(hours=1),
                                           attendees=("我",))
        moved = await self.ag.update_event(A, event.id, start=T0 + timedelta(minutes=30))
        assert (moved.title, moved.start, moved.end, moved.attendees) == (
            "会", T0 + timedelta(minutes=30), T0 + timedelta(hours=1), ("我",))
        with pytest.raises(ValueError):
            await self.ag.update_event(A, event.id, end=T0)

    async def test_updates_accept_labels_and_origin(self) -> None:
        """第 2 波 I1（L4 B2）：``update_todo``、``complete_todo``、``update_event`` 收关键字参数
        ``labels``、``origin``（加法）；主人本人带上自己的标签与 ``owner_said`` 照常办成。"""
        honest: dict[str, Any] = {"labels": [OWNER_LABEL], "origin": Origin.OWNER_SAID}
        todo = await self.ag.create_todo(A, "写周报")
        assert (await self.ag.update_todo(A, todo.id, title="写月报", **honest)).title == "写月报"
        assert (await self.ag.complete_todo(A, todo.id, **honest)).status == "done"
        event = await self.ag.create_event(A, "会", T0, T0 + timedelta(hours=1))
        moved = await self.ag.update_event(A, event.id, title="周会", **honest)
        assert moved.title == "周会"

    async def test_rejects_naive_datetimes(self) -> None:
        """不带时区的时间一律拒绝。"""
        naive = datetime(2026, 12, 1, 9)
        with pytest.raises(ValueError, match="时区"):
            await self.ag.create_todo(A, "x", due=naive)
        with pytest.raises(ValueError, match="时区"):
            await self.ag.create_event(A, "x", naive, naive + timedelta(hours=1))
        with pytest.raises(ValueError, match="时区"):
            await self.ag.set_reminder(A, naive, "x")

    # ---- 标签 ----

    async def test_label_is_stored(self) -> None:
        """新建时给的标签跟着记录存下；不给就是主人标签（R3：含外部内容的新建标 external）。"""
        todo = await self.ag.create_todo(A, "外来的", label=EXTERNAL_LABEL)
        event = await self.ag.create_event(A, "外来的", T0, T0 + timedelta(hours=1),
                                           label=EXTERNAL_LABEL)
        rem = await self.ag.set_reminder(A, T0, "外来的", label=EXTERNAL_LABEL)
        mine = await self.ag.create_todo(A, "我说的")
        for ref in (todo.id, event.id, rem.id):
            assert await self.stored_label(self.ag, A, ref) == EXTERNAL_LABEL
        assert await self.stored_label(self.ag, A, mine.id) == OWNER_LABEL

    # ---- 隔离 ----

    async def test_isolates_owners(self) -> None:
        """主人 B 看不到、改不了主人 A 的待办与日程。"""
        todo = await self.ag.create_todo(A, "甲")
        await self.ag.create_event(A, "乙", T0, T0 + timedelta(hours=1))
        assert await self.ag.list_todos(B) == []
        assert await self.ag.list_events(B, T0 - timedelta(days=1), T0 + timedelta(days=1)) == []
        with pytest.raises(NotFoundError):
            await self.ag.complete_todo(B, todo.id)
        assert await self.stored_label(self.ag, B, todo.id) is None

    # ---- 标签（第 2 波 I1） ----

    async def test_todo_returns_stored_label(self) -> None:
        """待办、日程、承诺都交回存着的标签：新建交回的、列出来的、今天的概览里的都一样。"""
        todo = await self.ag.create_todo(A, "按邮件回电话", due=T0, label=EXTERNAL_LABEL)
        own = await self.ag.create_todo(A, "交报告", due=T0)
        assert (todo.label, own.label) == (EXTERNAL_LABEL, OWNER_LABEL)
        listed = {t.id: t.label for t in await self.ag.list_todos(A)}
        assert listed == {todo.id: EXTERNAL_LABEL, own.id: OWNER_LABEL}
        event = await self.ag.create_event(A, "外面的会", T0, T0 + timedelta(hours=1),
                                           label=EXTERNAL_LABEL)
        assert event.label == EXTERNAL_LABEL
        [seen] = await self.ag.list_events(A, T0 - timedelta(hours=1), T0 + timedelta(hours=2))
        assert seen.label == EXTERNAL_LABEL
        await self.seed_commitment(self.ag, A, CommitmentDue("c1", "回电话", T0, "老王",
                                                             label=EXTERNAL_LABEL))
        summary = await self.ag.today(A)
        assert [e.label for e in summary.events] == [EXTERNAL_LABEL]
        assert {t.label for t in summary.todos_due} == {EXTERNAL_LABEL, OWNER_LABEL}
        assert [c.label for c in summary.commitments_due] == [EXTERNAL_LABEL]
