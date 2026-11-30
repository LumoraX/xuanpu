"""各上下文 api 协议的假实现契约测试（规范第 7.7 节）：行为与按主人隔离。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from server.contexts.agenda.api import CommitmentDue, Conflict
from server.contexts.governance.api import PendingDecision, Record
from server.contexts.memory.api import AssertionDraft, Entity, SubjectRef
from server.contexts.steward.commission.api import Blocker, CommissionStep
from server.contexts.workshop.api import ArtisanInfo, JobSpec
from server.kernel.errors import ConflictError, NotFoundError
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL, Actor
from tests.fakes.agenda import FakeAgenda
from tests.fakes.commission import FakeCommission
from tests.fakes.governance import FakeGovernance
from tests.fakes.memory import FakeMemory
from tests.fakes.owner import FakeOwnerProfiles
from tests.fakes.scope import scope_for
from tests.fakes.vault import FakeVault
from tests.fakes.workshop import FakeWorkshop

A = scope_for("own_a")
B = scope_for("own_b")
T0 = datetime(2026, 12, 1, 8, 30, tzinfo=UTC)


def draft(value: str = "喜欢茶", **kw: object) -> AssertionDraft:
    """造一份主人亲口说的草稿。"""
    args: dict[str, object] = {"subject": SubjectRef("self", "我"), "predicate": "prefers",
                               "value": value, "provenance": "owner_said",
                               "source_kind": "conversation", "source_ref": None,
                               "label": OWNER_LABEL}
    args.update(kw)
    return AssertionDraft(**args)  # type: ignore[arg-type]


# ---- 值类型规则 ----


def test_blocker_requires_three_parts() -> None:
    """卡点三项缺任何一项都拒绝。"""
    with pytest.raises(ValueError, match="卡点"):
        Blocker("", ("换法子",), "要密码")
    with pytest.raises(ValueError, match="卡点"):
        Blocker("连不上", (), "要密码")
    with pytest.raises(ValueError, match="卡点"):
        Blocker("连不上", ("换法子",), "")
    assert Blocker("连不上", ("换法子",), "要密码").reason == "连不上"


def test_external_assertion_only_pending() -> None:
    """含外部内容的草稿只能 pending。"""
    with pytest.raises(ValueError, match="pending"):
        draft(label=EXTERNAL_LABEL, provenance="owner_said")
    assert draft(label=EXTERNAL_LABEL, provenance="pending").provenance == "pending"


# ---- 记忆 ----


async def test_fake_memory_forget_removes_value() -> None:
    """忘掉之后找不到。"""
    mem = FakeMemory()
    item = await mem.record(A, draft())
    assert [a.id for a in await mem.find(A, text="茶")] == [item.id]
    await mem.forget(A, item.id)
    assert await mem.find(A, text="茶") == []


async def test_fake_memory_correct_and_preferences() -> None:
    """改正后只剩新值；偏好只含 prefers 开头的自述。"""
    mem = FakeMemory()
    item = await mem.record(A, draft())
    new = await mem.correct(A, item.id, "喜欢咖啡")
    assert new.revision_id != item.revision_id
    assert [a.value for a in await mem.preferences(A)] == ["喜欢咖啡"]


async def test_fake_memory_isolates_owners() -> None:
    """主人 B 看不到也改不了主人 A 的记忆与实体。"""
    mem = FakeMemory()
    item = await mem.record(A, draft())
    await mem.add_entity(A, Entity("ent_1", "person", "张三", ("老张",), OWNER_LABEL))
    assert await mem.find(B) == []
    assert await mem.entity(B, "ent_1") is None
    assert [e.id for e in await mem.entities(A, q="老张")] == ["ent_1"]
    with pytest.raises(NotFoundError):
        await mem.forget(B, item.id)


# ---- 事务 ----


async def test_fake_agenda_conflicts_reports_tight() -> None:
    """8:30–8:50 与 9:00 间隔 10 分钟，阈值 30 分钟报 tight。"""
    ag = FakeAgenda()
    first = await ag.create_event(A, "晨会", T0, T0 + timedelta(minutes=20))
    second = await ag.create_event(A, "评审", T0 + timedelta(minutes=30), T0 + timedelta(hours=1))
    found = await ag.conflicts(A, T0 - timedelta(hours=1), T0 + timedelta(hours=3))
    assert found == [Conflict("tight", first.id, second.id, gap_minutes=10)]
    assert await ag.conflicts(A, T0 - timedelta(hours=1), T0 + timedelta(hours=3),
                              tight_minutes=5) == []


async def test_fake_agenda_conflicts_sweeps_all_pairs() -> None:
    """长日程与后面每一条都比：A 9-12、B 9:30-10、C 10:30-11 报 A/B、A/C 重叠，B/C 间隔 30 不算紧。"""
    ag = FakeAgenda()
    nine = datetime(2026, 12, 1, 9, tzinfo=UTC)
    # 故意乱序创建
    c = await ag.create_event(A, "C", nine + timedelta(minutes=90), nine + timedelta(hours=2))
    a = await ag.create_event(A, "A", nine, nine + timedelta(hours=3))
    b = await ag.create_event(A, "B", nine + timedelta(minutes=30), nine + timedelta(hours=1))
    found = await ag.conflicts(A, nine - timedelta(hours=1), nine + timedelta(hours=5))
    assert found == [Conflict("overlap", a.id, b.id, None), Conflict("overlap", a.id, c.id, None)]
    wide = await ag.conflicts(A, nine - timedelta(hours=1), nine + timedelta(hours=5),
                              tight_minutes=31)
    assert Conflict("tight", b.id, c.id, 30) in wide


async def test_fake_agenda_back_to_back_is_tight() -> None:
    """背靠背（间隔 0）算 tight，gap_minutes 为 0。"""
    ag = FakeAgenda()
    one = await ag.create_event(A, "一", T0, T0 + timedelta(hours=1))
    two = await ag.create_event(A, "二", T0 + timedelta(hours=1), T0 + timedelta(hours=2))
    assert await ag.conflicts(A, T0, T0 + timedelta(hours=3)) == [
        Conflict("tight", one.id, two.id, 0)]


async def test_fake_agenda_event_crossing_midnight() -> None:
    """跨午夜的日程在两天的区间里都出现，也能与次日早上的日程冲突。"""
    ag = FakeAgenda()
    late = datetime(2026, 12, 1, 23, 30, tzinfo=UTC)
    night = await ag.create_event(A, "夜班", late, late + timedelta(hours=1))
    early = await ag.create_event(A, "早会", late + timedelta(minutes=45),
                                  late + timedelta(hours=2))
    day2 = datetime(2026, 12, 2, tzinfo=UTC)
    assert [e.id for e in await ag.list_events(A, day2, day2 + timedelta(days=1))] == [
        night.id, early.id]
    assert await ag.conflicts(A, day2, day2 + timedelta(days=1)) == [
        Conflict("overlap", night.id, early.id, None)]


async def test_fake_agenda_today_uses_owner_timezone() -> None:
    """today 按各主人自己的时区：同一时刻，北京已是 12-01 16:30，纽约还是 12-01 03:30。"""
    profiles = FakeOwnerProfiles(timezone="Asia/Shanghai")
    profiles.set("own_b", timezone="America/New_York")
    ag = FakeAgenda(profiles=profiles, clock=lambda: T0)
    one = await ag.create_event(A, "甲", T0, T0 + timedelta(hours=1))
    two = await ag.create_event(A, "乙", T0 + timedelta(minutes=30), T0 + timedelta(hours=2))
    todo = await ag.create_todo(A, "交报告", due=T0)
    await ag.add_commitment(A, CommitmentDue("c1", "回电话", T0, "老王"))
    rem = await ag.set_reminder(A, T0, "吃药", matter_id="m1")
    summary = await ag.today(A)
    assert summary.date.isoformat() == "2026-12-01" and summary.timezone == "Asia/Shanghai"
    assert summary.conflicts == (Conflict("overlap", one.id, two.id, None),)
    assert [t.id for t in summary.todos_due] == [todo.id]
    assert [c.id for c in summary.commitments_due] == ["c1"]
    assert summary.reminders == (rem,) and rem.status == "scheduled"
    other = await ag.today(B)
    assert other.timezone == "America/New_York" and other.date.isoformat() == "2026-12-01"
    assert other.events == ()
    assert (await ag.complete_todo(A, todo.id)).status == "done"


async def test_fake_agenda_update_unset_vs_none() -> None:
    """update_todo：UNSET 不动，None 清空截止时间。"""
    ag = FakeAgenda()
    todo = await ag.create_todo(A, "写周报", due=T0, matter_id="m1")
    same = await ag.update_todo(A, todo.id, title="写月报")
    assert (same.title, same.due, same.matter_id) == ("写月报", T0, "m1")
    cleared = await ag.update_todo(A, todo.id, due=None)
    assert cleared.due is None and cleared.matter_id == "m1"


async def test_fake_agenda_rejects_naive_datetimes() -> None:
    """不带时区的时间一律拒绝。"""
    ag = FakeAgenda()
    naive = datetime(2026, 12, 1, 9)
    with pytest.raises(ValueError, match="时区"):
        await ag.create_todo(A, "x", due=naive)
    with pytest.raises(ValueError, match="时区"):
        await ag.create_event(A, "x", naive, naive + timedelta(hours=1))
    with pytest.raises(ValueError, match="时区"):
        await ag.set_reminder(A, naive, "x")


async def test_fake_agenda_isolates_owners() -> None:
    """主人 B 看不到主人 A 的待办与日程。"""
    ag = FakeAgenda()
    await ag.create_todo(A, "甲")
    await ag.create_event(A, "乙", T0, T0 + timedelta(hours=1))
    assert await ag.list_todos(B) == []
    assert await ag.list_events(B, T0 - timedelta(days=1), T0 + timedelta(days=1)) == []


# ---- 工坊 ----

ARTISAN = ArtisanInfo("art_1", "文书", "写作", ("text",), ("doc",), "1")


async def test_fake_workshop_dispatch_records_spec_and_drives_state() -> None:
    """派工记下 JobSpec；测试推动状态；终态不能取消。"""
    ws = FakeWorkshop(artisans=[ARTISAN])
    spec = JobSpec("art_1", "写周报", expected=("doc",))
    job = await ws.dispatch(A, spec)
    assert (await ws.status(A, job)).state == "queued"
    assert await ws.spec_of(A, job) == spec
    await ws.set_state(A, job, "accepted", artifact_ids=("art_x",))
    assert (await ws.status(A, job)).artifact_ids == ("art_x",)
    with pytest.raises(Exception, match="不能取消"):
        await ws.cancel(A, job)
    with pytest.raises(NotFoundError):
        await ws.dispatch(A, JobSpec("nobody", "x"))


async def test_fake_workshop_isolates_owners() -> None:
    """主人 B 查不到主人 A 的派工。"""
    ws = FakeWorkshop(artisans=[ARTISAN])
    job = await ws.dispatch(A, JobSpec("art_1", "x"))
    with pytest.raises(NotFoundError):
        await ws.status(B, job)
    assert await ws.artisans(B) == [ARTISAN]


# ---- 资料库 ----


async def test_vault_store_with_file_id_adds_version() -> None:
    """给 file_id 加新版本，不给就新建；旧版本仍可取。"""
    vault = FakeVault()
    v1 = await vault.store(A, "a.txt", b"one", "text/plain", label=OWNER_LABEL, matter_id="m1")
    v2 = await vault.store(A, "a.txt", b"three", "text/plain", label=OWNER_LABEL, file_id=v1.id)
    other = await vault.store(A, "b.txt", b"x", "text/plain", label=OWNER_LABEL)
    assert (v1.version, v2.version, v2.id, other.id != v1.id) == (1, 2, v1.id, True)
    assert [r.version for r in await vault.versions(A, v1.id)] == [1, 2]
    assert (await vault.get(A, v1.id)).data == b"three"
    assert (await vault.get(A, v1.id, version=1)).ref.version == 1
    assert [r.id for r in await vault.list(A, "m1")] == [v1.id]


async def test_fake_vault_isolates_owners() -> None:
    """主人 B 取不到主人 A 的文件，也不能给它加版本。"""
    vault = FakeVault()
    ref = await vault.store(A, "a", b"x", "text/plain", label=OWNER_LABEL)
    assert await vault.list(B) == []
    with pytest.raises(NotFoundError):
        await vault.get(B, ref.id)
    with pytest.raises(NotFoundError):
        await vault.store(B, "a", b"y", "text/plain", label=OWNER_LABEL, file_id=ref.id)


# ---- 委托 ----


async def test_commission_get_and_open_list() -> None:
    """get 取得到；收口后不在 open_commissions 里；卡住再前进会解开。"""
    cm = FakeCommission()
    one = await cm.open(A, "订机票", source_message_id="msg_1")
    two = await cm.open(A, "写周报", source_message_id="msg_2")
    assert one.state == "opened" and await cm.get(A, "nope") is None
    assert (await cm.advance(A, one.id, CommissionStep("dispatched", "已派"))).state == "dispatched"
    blocked = await cm.block(A, one.id, Blocker("缺证件", ("改天",), "护照号"))
    assert blocked.state == "blocked" and blocked.blocker is not None
    resumed = await cm.advance(A, one.id, CommissionStep("progress", "补上了"))
    assert resumed.state == "dispatched" and resumed.blocker is None
    await cm.close(A, one.id, "已订")
    assert [c.id for c in await cm.open_commissions(A)] == [two.id]
    assert (await cm.get(A, one.id)) is not None


async def test_commission_transition_table() -> None:
    """转换表每一行：合法的走得通，不合法的抛 ConflictError，closed 是终态。"""
    cm = FakeCommission()
    disp, prog, acc = (CommissionStep(k, "步") for k in ("dispatched", "progress", "accepted"))
    blocker = Blocker("缺证件", ("改天",), "护照号")

    c1 = await cm.open(A, "x", source_message_id="m")
    with pytest.raises(ConflictError):  # opened 不能直接 accepted
        await cm.advance(A, c1.id, acc)
    assert (await cm.advance(A, c1.id, prog)).state == "opened"  # progress 保持状态
    assert (await cm.advance(A, c1.id, disp)).state == "dispatched"
    with pytest.raises(ConflictError):  # dispatched 不能再 dispatched
        await cm.advance(A, c1.id, disp)
    assert (await cm.block(A, c1.id, blocker)).state == "blocked"
    with pytest.raises(ConflictError):  # blocked 不能再 block，也不能 accepted
        await cm.block(A, c1.id, blocker)
    with pytest.raises(ConflictError):
        await cm.advance(A, c1.id, acc)
    unblocked = await cm.advance(A, c1.id, disp)  # blocked → dispatched，清卡点
    assert unblocked.state == "dispatched" and unblocked.blocker is None
    assert (await cm.advance(A, c1.id, acc)).state == "accepted"
    with pytest.raises(ConflictError):  # accepted 不能卡住
        await cm.block(A, c1.id, blocker)
    assert (await cm.close(A, c1.id, "完成")).state == "closed"
    for op in (cm.advance(A, c1.id, prog), cm.block(A, c1.id, blocker), cm.close(A, c1.id, "再")):
        with pytest.raises(ConflictError):
            await op

    c2 = await cm.open(A, "y", source_message_id="m")  # opened 可直接 block 与 close
    assert (await cm.block(A, c2.id, blocker)).state == "blocked"
    assert (await cm.advance(A, c2.id, prog)).state == "dispatched"
    assert (await cm.close(A, c2.id, "弃")).state == "closed"


async def test_fake_commission_isolates_owners() -> None:
    """主人 B 取不到也推不动主人 A 的委托。"""
    cm = FakeCommission()
    one = await cm.open(A, "x", source_message_id="m")
    assert await cm.get(B, one.id) is None and await cm.open_commissions(B) == []
    with pytest.raises(NotFoundError):
        await cm.close(B, one.id, "越权")


# ---- 治理 ----


async def test_fake_governance_records_newest_first_paging_and_undo() -> None:
    """留痕新的在前（时间相同按 id 倒序）；after 翻页；重复 id、未知 after 与未知 undo_id 拒绝。"""
    gov = FakeGovernance()
    actor = Actor("butler", "butler")
    await gov.add_record(A, Record("r0", T0, actor, "act", "做了", "u0"))
    await gov.add_record(A, Record("r1", T0 + timedelta(minutes=1), actor, "act", "做了", "u1"))
    await gov.add_record(A, Record("r2", T0 + timedelta(minutes=1), actor, "act", "做了", "u2"))
    assert [r.id for r in await gov.records(A, limit=2)] == ["r2", "r1"]
    assert [r.id for r in await gov.records(A, after="r1")] == ["r0"]
    with pytest.raises(ConflictError):
        await gov.add_record(A, Record("r0", T0, actor, "act", "重复", None))
    with pytest.raises(NotFoundError):
        await gov.records(A, after="nope")
    await gov.undo(A, "u1")
    assert await gov.undone(A) == {"u1"}
    with pytest.raises(NotFoundError):
        await gov.undo(A, "nope")


async def test_fake_governance_isolates_owners() -> None:
    """主人 B 看不到主人 A 的待决与留痕，也撤不了。"""
    gov = FakeGovernance()
    await gov.add_decision(A, PendingDecision("d1", "要发邮件", T0, None))
    await gov.add_record(A, Record("r0", T0, Actor("owner", "own_a"), "act", "做了", "u0"))
    assert [d.decision_id for d in await gov.pending_decisions(A)] == ["d1"]
    assert await gov.pending_decisions(B) == [] and await gov.records(B) == []
    with pytest.raises(NotFoundError):
        await gov.undo(B, "u0")
