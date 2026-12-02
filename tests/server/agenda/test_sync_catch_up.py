"""重试认领正本那一份后的补写：只在正本那边没被改过时补写，补写带标签，闸门不放行时停下告诉主人。

经连接上下文真的过闸包装（``GatedCalendar``）走：到点的重试在系统作用域里跑，补写不带标签会被
当成外部内容、被 R1 拦下。
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, cast
from zoneinfo import ZoneInfo

import anyio

from server.contexts.agenda.application.store import AgendaStore
from server.contexts.connections.application.gated import GateCall, GatedCalendar
from server.kernel.config_sections.agenda import AgendaSection
from server.kernel.connectors.sources import EventPatch
from server.kernel.gate.ports import Origin
from server.kernel.scope import EXTERNAL_LABEL
from tests.fakes.scope import scope_for
from tests.fakes.sources import FakeCalendar

if TYPE_CHECKING:
    from server.contexts.connections.application.guard import ConnectionGuard
    from server.kernel.connectors.sources import EventDraft, ExternalEvent
    from server.kernel.scope import Scope
    from tests.server.agenda.harness import Harness

A = scope_for("own_a")
SH = ZoneInfo("Asia/Shanghai")
NINE = datetime(2026, 12, 2, 9, tzinfo=SH)


class SlowCalendar(FakeCalendar):
    """第一次建日程时来源那边建好了，但回得太慢（写超时）。"""

    def __init__(self) -> None:
        """第一次慢。"""
        super().__init__(source_id="feishu.calendar")
        self.slow = True

    async def create_event(self, scope: Scope, draft: EventDraft) -> ExternalEvent:
        """先建好，第一次再拖一秒才回。"""
        made = await super().create_event(scope, draft)
        if self.slow:
            self.slow = False
            await anyio.sleep(1)
        return made


class OpenGuard:
    """连接守卫的替身：连接总是能用（这里只看闸门）。"""

    async def check(self, scope: Scope, provider: str, kind: str) -> None:
        """总能用。"""

    async def succeeded(self, scope: Scope, conn: Any) -> None:
        """不记。"""


def _gated(h: Harness) -> tuple[SlowCalendar, GatedCalendar]:
    """装上过闸的慢日历（与事务共用一个闸门），写正本限时 0.05 秒；要在 ``install`` 之前调。"""
    base = h.ports
    h.ports = lambda: replace(  # type: ignore[method-assign]
        base(), settings=AgendaSection(source_write_timeout_seconds=0.05))
    raw = SlowCalendar()
    call = GateCall(gate=lambda: h.gate, guard=cast("ConnectionGuard", OpenGuard()))
    gated = GatedCalendar(raw, provider="feishu", call=call)
    h.sources.connect("own_a", "calendar", gated, primary=True)
    return raw, gated


async def _park(h: Harness, **extra: Any) -> str:
    """主人新建一条，第一次写超时，存本地等重试；交回本地 id。"""
    made = await h.bus.dispatch(A, "agenda.create_event", {
        "title": "评审", "start": NINE, "end": NINE + timedelta(hours=1), **extra})
    assert made.ok, made.reason
    return str(made.data["id"])


def _patch_requests(h: Harness) -> list[Any]:
    """闸门收到的补写请求。"""
    return [d for d in h.gate.decisions.values()
            if d.request.action == "connections.feishu.calendar.update_event"]


async def test_timer_retry_keeps_source_side_edit(h: Harness) -> None:
    """正本那边被主人挪了时间：到点重试认领那一份，不把本地的旧时间写回去（内容以正本为准）。"""
    raw, _ = _gated(h)
    h.install()
    await _park(h)
    (landed,) = await raw.list_events(A, start=NINE, end=NINE + timedelta(hours=1))
    moved = NINE + timedelta(minutes=30)
    await raw.update_event(A, landed.external_id,
                           EventPatch(start=moved, end=NINE + timedelta(hours=2)))
    await h.tick(61)
    after = await raw.get_event(A, landed.external_id)
    assert after is not None and after.start == moved
    assert _patch_requests(h) == []
    (link,) = await AgendaStore(h.storage).all(A, "link")
    assert link.body["external_id"] == landed.external_id


async def test_timer_retry_pushes_local_edit_with_label(h: Harness) -> None:
    """正本那边没动、主人在玄圃改了标题：系统作用域里的重试带上条目标签补写，闸门放行。"""
    raw, _ = _gated(h)
    h.install()
    local = await _park(h)
    assert (await h.bus.dispatch(A, "agenda.update_event",
                                 {"event_id": local, "title": "定稿评审"})).ok
    await h.tick(61)
    (event,) = await raw.list_events(A, start=NINE, end=NINE + timedelta(hours=1))
    assert event.title == "定稿评审"
    (patch,) = _patch_requests(h)
    assert patch.verdict == "allow" and patch.request.scope.actor.kind == "system"
    assert all(label.trust == "owner" for label in patch.request.input_labels)
    assert await AgendaStore(h.storage).all(A, "event") == []


async def test_both_sides_edited_source_wins(h: Harness) -> None:
    """两边都改了：正本为准，不覆盖正本那边的修改。"""
    raw, _ = _gated(h)
    h.install()
    local = await _park(h)
    assert (await h.bus.dispatch(A, "agenda.update_event",
                                 {"event_id": local, "title": "本地改名"})).ok
    (landed,) = await raw.list_events(A, start=NINE, end=NINE + timedelta(hours=1))
    await raw.update_event(A, landed.external_id, EventPatch(title="正本改名"))
    await h.tick(61)
    after = await raw.get_event(A, landed.external_id)
    assert after is not None and after.title == "正本改名"
    assert _patch_requests(h) == []


async def test_denied_catch_up_stops_and_tells_owner(h: Harness) -> None:
    """外来内容引出的那条在等写进正本时被主人改过：补写是修改，R1 拦下；不吞、不无限重试，
    留在本地等主人手动再写，并告诉主人自动重试停了。"""
    raw, _ = _gated(h)
    h.install()
    butler = A.as_actor(replace(A.actor, kind="butler", id="butler"))
    made = await h.bus.dispatch(butler, "agenda.create_event", {
        "title": "评审", "start": NINE, "end": NINE + timedelta(hours=1)},
        labels=[EXTERNAL_LABEL], origin=Origin.EXTERNAL_DERIVED)
    assert made.ok, made.reason
    local = str(made.data["id"])
    assert (await h.bus.dispatch(A, "agenda.update_event",
                                 {"event_id": local, "title": "定稿评审"})).ok
    await h.tick(61)
    (patch,) = _patch_requests(h)
    assert patch.verdict == "deny" and patch.rule == "R1"
    doc = await AgendaStore(h.storage).get(A, "event", local)
    assert doc is not None and doc.body["sync"] == "pending_push"
    assert doc.body["last_error_code"] == "gate_denied"
    assert [n.title for _, n, _ in h.notifier.sent][-1] == "自动重试停了"
    await h.tick(24 * 3600)
    assert len(_patch_requests(h)) == 1  # 没有再自动重试
