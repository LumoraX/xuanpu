"""写不进正本之后：按退避重试、恢复后恰好一条、改过的内容照样写进去、旧 id 仍认得、手动重试。"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from server.contexts.agenda.application.reader import AgendaReader
from server.contexts.agenda.application.store import AgendaStore
from server.kernel.connectors.sources import ReauthRequired, SourceWriteFailed
from tests.fakes.scope import scope_for
from tests.fakes.sources import FakeCalendar, FakeTodos

if TYPE_CHECKING:
    from server.kernel.commands import CommandResult
    from server.kernel.connectors.sources import EventDraft, ExternalEvent
    from server.kernel.scope import Scope
    from tests.server.agenda.harness import Harness

A = scope_for("own_a")
SH = ZoneInfo("Asia/Shanghai")
NINE = datetime(2026, 12, 2, 9, tzinfo=SH)


async def _do(h: Harness, name: str, payload: dict[str, Any]) -> CommandResult:
    """以主人 A 的身份派发。"""
    return await h.bus.dispatch(A, name, payload)


class FlakyCalendar(FakeCalendar):
    """只让「建日程」失败的假日历（读照常：建日程前要读来算撞车）。"""

    def __init__(self) -> None:
        """没有排着的失败。"""
        super().__init__()
        self.create_failures: list[Exception] = []

    async def create_event(self, scope: Scope, draft: EventDraft) -> ExternalEvent:
        """有排着的失败就抛，否则照常建。"""
        if self.create_failures:
            raise self.create_failures.pop(0)
        return await super().create_event(scope, draft)


def _calendar(h: Harness) -> FlakyCalendar:
    """接上一个作为正本的假日历。"""
    cal = FlakyCalendar()
    h.sources.connect("own_a", "calendar", cal, primary=True)
    return cal


async def _source_events(cal: FakeCalendar) -> list[str]:
    """来源那边当天的日程标题。"""
    return [e.title for e in await cal.list_events(A, start=NINE - timedelta(hours=9),
                                                    end=NINE + timedelta(hours=15))]


async def _merged(h: Harness) -> list[str]:
    """合并视图里当天的日程引用。"""
    views, _ = await AgendaReader(h.ports).list_events(A, NINE - timedelta(hours=9),
                                                       NINE + timedelta(hours=15))
    return [v.ref for v in views]


async def test_recovers_exactly_once(h: Harness) -> None:
    """验收 5 后半：来源恢复后一分钟的重试写进去恰好一次，本地那份转成链接，合并视图只有一条。"""
    h.install()
    cal = _calendar(h)
    cal.create_failures.append(SourceWriteFailed(True))
    local = (await _do(h, "agenda.create_event", {"title": "评审", "start": NINE,
                                                  "end": NINE + timedelta(hours=1)})).data["id"]
    assert local.startswith("ev_") and await _source_events(cal) == []
    await h.tick(60)
    assert await _source_events(cal) == ["评审"]
    assert await AgendaStore(h.storage).all(A, "event") == []
    merged = await _merged(h)
    assert len(merged) == 1 and merged[0].startswith("ext:fake.calendar:")
    recovered = await h.storage.read(A, types=["agenda.SyncRecovered"])
    assert [e.payload["item_id"] for e in recovered] == [local]
    await h.tick(86400)
    assert await _source_events(cal) == ["评审"]
    assert await h.scheduler.pending(A, topic="agenda.sync") == []


async def test_backoff_until_daily(h: Harness) -> None:
    """一直写不进去：依次隔 1 分、5 分、30 分、2 时、6 时、1 天再试；只在第一次告诉主人。"""
    h.install()
    todos = FakeTodos()
    h.sources.connect("own_a", "todo", todos, primary=True)
    todos.fail_next(SourceWriteFailed(True))
    ref = (await _do(h, "agenda.create_todo", {"title": "报销"})).data["id"]
    gaps = []
    for _ in range(6):
        (timer,) = await h.scheduler.pending(A, topic="agenda.sync")
        gaps.append((timer.at - h.now()).total_seconds())
        todos.fail_next(SourceWriteFailed(True))
        await h.tick((timer.at - h.now()).total_seconds())
    assert gaps == [60, 300, 1800, 7200, 21600, 86400]
    assert len(h.notifier.sent) == 1
    doc = await AgendaStore(h.storage).get(A, "todo", ref)
    assert doc is not None and doc.body["attempts"] == 7


async def test_edit_while_pending_pushes_latest(h: Harness) -> None:
    """还在等写进正本时主人改了标题：重试写进去的是改过的，且只写一次。"""
    h.install()
    cal = _calendar(h)
    cal.create_failures.append(SourceWriteFailed(True))
    ref = (await _do(h, "agenda.create_event", {"title": "初稿", "start": NINE,
                                                "end": NINE + timedelta(hours=1)})).data["id"]
    assert ref.startswith("ev_")
    assert (await _do(h, "agenda.update_event", {"event_id": ref, "title": "定稿"})).ok
    await h.tick(60)
    assert await _source_events(cal) == ["定稿"]


async def test_old_local_id_resolves_after_recovery(h: Harness) -> None:
    """恢复之后用旧的本地 id 改日程：认得，改到正本那条上。"""
    h.install()
    cal = _calendar(h)
    cal.create_failures.append(ReauthRequired("conn_1"))
    ref = (await _do(h, "agenda.create_event", {"title": "旧名", "start": NINE,
                                                "end": NINE + timedelta(hours=1)})).data["id"]
    assert ref.startswith("ev_")
    await h.tick(60)
    renamed = await _do(h, "agenda.update_event", {"event_id": ref, "title": "新名"})
    assert renamed.ok and renamed.data["id"].startswith("ext:")
    assert await _source_events(cal) == ["新名"]


async def test_manual_retry_sync(h: Harness) -> None:
    """手动重试写进去之后撤回：正本那边这条被删；排着的自动重试也取消了。"""
    h.install()
    todos = FakeTodos()
    h.sources.connect("own_a", "todo", todos, primary=True)
    todos.fail_next(SourceWriteFailed(True))
    ref = (await _do(h, "agenda.create_todo", {"title": "交表"})).data["id"]
    pushed = await _do(h, "agenda.retry_sync", {"item_id": ref})
    assert pushed.ok and pushed.data["id"].startswith("ext:fake.todo:")
    assert await h.scheduler.pending(A, topic="agenda.sync") == []
    assert pushed.undo is not None and (await h.undo.undo(A, pushed.undo.undo_id)).ok
    assert await todos.list_todos(A) == []


async def test_reauth_counts_as_failure(h: Harness) -> None:
    """要重新授权也算写不进去：存本地，原因记成 reauth_required。"""
    h.install()
    todos = FakeTodos()
    h.sources.connect("own_a", "todo", todos, primary=True)
    todos.fail_next(ReauthRequired("conn_1"))
    ref = (await _do(h, "agenda.create_todo", {"title": "续费"})).data["id"]
    doc = await AgendaStore(h.storage).get(A, "todo", ref)
    assert doc is not None
    assert (doc.body["sync"], doc.body["last_error_code"]) == ("pending_push", "reauth_required")
