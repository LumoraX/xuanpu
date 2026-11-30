"""概览四块与通知投影：各取各的、失败隔离、未读在前、重送幂等、主人隔离。"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from jsonschema import Draft202012Validator, FormatChecker

from server.contexts.experience.overview import (
    NOTIFICATIONS_HANDLER,
    NOTIFY_TYPES,
    NotificationProjection,
    OverviewService,
)
from server.contexts.governance.api import PendingDecision
from server.contexts.steward.commission.api import Blocker, CommissionStep
from server.contexts.steward.commission.application.service import CommissionService
from server.kernel.events.dispatcher import DurableDispatcher
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL
from server.kernel.storage.memory import MemoryStorage
from tests.fakes.agenda import FakeAgenda
from tests.fakes.governance import FakeGovernance
from tests.fakes.owner import FakeOwnerProfiles
from tests.fakes.scheduler import FakeClock, FakeScheduler
from tests.fakes.scope import FakeScopeIssuer, scope_for

if TYPE_CHECKING:
    from server.contexts.agenda.api import TodaySummary

_VALIDATOR = Draft202012Validator(
    json.loads(Path("spec/experience/v1/overview.schema.json").read_text("utf-8")),
    format_checker=FormatChecker())
T0 = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)
A = scope_for("own_a")
B = scope_for("own_b")


class _Env:
    """一套接好的概览环境。"""

    def __init__(self) -> None:
        """造存储、各来源、分发器与概览服务。"""
        self.storage = MemoryStorage(clock=lambda: T0)
        self.agenda = FakeAgenda(self.storage, profiles=FakeOwnerProfiles(), clock=lambda: T0)
        self.governance = FakeGovernance(self.storage)
        self.scheduler = FakeScheduler(FakeClock(T0), self.storage)
        self.commissions = CommissionService(self.storage, self.scheduler, now=lambda: T0)
        self.projection = NotificationProjection(lambda: self.storage, FakeScopeIssuer)
        self.dispatcher = DurableDispatcher(self.storage, self.storage,  # type: ignore[arg-type]
                                            issuer=FakeScopeIssuer(), now=lambda: T0)
        for name in NOTIFY_TYPES:
            self.dispatcher.on(name, self.projection, name=NOTIFICATIONS_HANDLER)
        self.dispatcher.attach()
        self.service = OverviewService(agenda=lambda: self.agenda,
                                       governance=lambda: self.governance,
                                       commissions=lambda: self.commissions,
                                       notifications=self.projection)

    async def emit(self, scope: Any, type: str, payload: dict[str, Any]) -> None:
        """提交一条 notify 事件并等分发完。"""
        async with self.storage.unit_of_work(scope) as uow:
            uow.events.append(type, payload, label=OWNER_LABEL)
        await self.dispatcher.idle()

    async def post(self, scope: Any, nid: str, at: datetime | None = None,
                   title: str = "t") -> None:
        """发一条 Posted。"""
        await self.emit(scope, "notify.NotificationPosted", {
            "notification_id": nid, "kind": "info", "urgency": "normal", "title": title,
            "ref": f"ref-{nid}", "proactive": False, "outcome": "delivered",
            "at": at or T0})


@pytest.fixture
def env(notify_events: None) -> _Env:
    """概览环境。"""
    return _Env()


def _ids(items: list[dict[str, Any]]) -> list[str]:
    """项 id 列表。"""
    return [i["id"] for i in items]


async def test_four_blocks_from_their_sources(env: _Env) -> None:
    """四块各取各的来源，整体过 schema。"""
    running = await env.commissions.open(A, "整理发票", source_message_id="m1")
    await env.commissions.advance(A, running.id, CommissionStep(
        "dispatched", "已派", expect_by=T0 + timedelta(hours=2)))
    stuck = await env.commissions.open(A, "订机票", source_message_id="m2")
    await env.commissions.block(A, stuck.id, Blocker("缺信息", ("改签",), "护照号"))
    await env.governance.add_decision(A, PendingDecision("d1", "是否付款", T0, None))
    await env.agenda.create_event(A, "开会", T0 + timedelta(hours=1), T0 + timedelta(hours=2))
    await env.agenda.create_todo(A, "交报告", due=T0 + timedelta(hours=3))
    await env.post(A, "n1", title="来了一条")
    out = await env.service.overview(A)
    _VALIDATOR.validate(out)
    assert "unavailable" not in out
    assert _ids(out["in_progress"]) == [f"commission:{running.id}"]
    assert out["in_progress"][0]["due_at"] == (T0 + timedelta(hours=2)).isoformat()
    assert set(_ids(out["waiting"])) == {"decision:d1", f"commission_blocked:{stuck.id}"}
    blocked = next(i for i in out["waiting"] if i["kind"] == "commission_blocked")
    assert blocked["title"] == "订机票：护照号"
    assert {i["kind"] for i in out["today"]} == {"event", "todo"}
    assert _ids(out["notifications"]) == ["notification:n1"]


async def test_agenda_failure_isolated(env: _Env, caplog: pytest.LogCaptureFixture) -> None:
    """日程取不到：其余三块照常，只记块名与异常类名。"""
    await env.governance.add_decision(A, PendingDecision("d1", "是否付款", T0, None))

    async def boom(scope: Any) -> TodaySummary:
        """模拟日程故障。"""
        raise RuntimeError("secret-content")

    env.agenda.today = boom  # type: ignore[method-assign]
    with caplog.at_level(logging.ERROR):
        out = await env.service.overview(A)
    _VALIDATOR.validate(out)
    assert out["unavailable"] == ["today"]
    assert out["today"] == []
    assert _ids(out["waiting"]) == ["decision:d1"]
    assert "secret-content" not in caplog.text
    assert "RuntimeError" in caplog.text


async def test_no_projection_marks_notifications_unavailable(env: _Env) -> None:
    """没接通知投影：通知块列进 unavailable。"""
    service = OverviewService(agenda=lambda: env.agenda, governance=lambda: env.governance,
                              commissions=lambda: env.commissions, notifications=None)
    out = await service.overview(A)
    assert out["unavailable"] == ["notifications"]
    assert out["notifications"] == []


async def test_notifications_unread_first_max_20(env: _Env) -> None:
    """25 条里 5 条已读：只给 20 条，且全是未读。"""
    for i in range(25):
        await env.post(A, f"n{i:02d}", at=T0 + timedelta(minutes=i))
    await env.emit(A, "notify.NotificationRead",
                   {"notification_ids": [f"n{i:02d}" for i in (3, 9, 10, 20, 24)]})
    out = await env.service.overview(A)
    _VALIDATOR.validate(out)
    ids = _ids(out["notifications"])
    assert len(ids) == 20
    assert not {f"notification:n{i:02d}" for i in (3, 9, 10, 20, 24)} & set(ids)
    assert ids[0] == "notification:n23"  # 未读里最新的在前


async def test_read_come_after_unread(env: _Env) -> None:
    """未读不足时已读补在后面，各自新的在前。"""
    for i in range(3):
        await env.post(A, f"n{i}", at=T0 + timedelta(minutes=i))
    await env.emit(A, "notify.NotificationRead", {"notification_ids": ["n2"]})
    items = await env.projection.latest(A)
    assert _ids(items) == ["notification:n1", "notification:n0", "notification:n2"]


async def test_merged_and_read_update_projection(env: _Env) -> None:
    """Merged 改条数与时间；Read 置已读，不认识的 id 跳过。"""
    await env.post(A, "n1", at=T0)
    await env.post(A, "n2", at=T0 + timedelta(minutes=1))
    later = T0 + timedelta(minutes=5)
    await env.emit(A, "notify.NotificationMerged",
                   {"notification_id": "n1", "merged_count": 3, "at": later})
    items = await env.projection.latest(A)
    assert _ids(items) == ["notification:n1", "notification:n2"]
    assert items[0]["due_at"] == later.strftime("%Y-%m-%dT%H:%M:%S.%fZ")  # 定宽 UTC
    doc = await env.storage.documents.get(A, "experience.notification", "n1")
    assert doc is not None and doc.body["merged_count"] == 3
    await env.emit(A, "notify.NotificationRead", {"notification_ids": ["n1", "ghost"]})
    items = await env.projection.latest(A)
    assert _ids(items) == ["notification:n2", "notification:n1"]


async def test_projection_idempotent_on_redelivery(env: _Env) -> None:
    """同一条 Posted 重送：已读与合并计数不被冲掉。"""
    await env.post(A, "n1")
    await env.emit(A, "notify.NotificationRead", {"notification_ids": ["n1"]})
    async with env.storage.unit_of_work(A) as uow:
        uow.events.append("notify.NotificationPosted", {
            "notification_id": "n1", "kind": "info", "urgency": "normal", "title": "t",
            "ref": None, "proactive": False, "outcome": "delivered", "at": T0},
            label=OWNER_LABEL)
    await env.dispatcher.idle()
    doc = await env.storage.documents.get(A, "experience.notification", "n1")
    assert doc is not None and doc.body["read"] is True and doc.body["ref"] == "ref-n1"


async def test_titles_truncated_to_80(env: _Env) -> None:
    """长标题截到 80 字，去掉换行。"""
    await env.governance.add_decision(A, PendingDecision("d1", "长\n" * 100, T0, None))
    await env.post(A, "n1", title="x" * 200)
    out = await env.service.overview(A)
    _VALIDATOR.validate(out)
    assert len(out["waiting"][0]["title"]) == 80
    assert "\n" not in out["waiting"][0]["title"]
    assert len(out["notifications"][0]["title"]) == 80


async def test_overview_owner_scoped(env: _Env) -> None:
    """主人 A 的东西主人 B 看不到。"""
    await env.post(A, "n1")
    await env.governance.add_decision(A, PendingDecision("d1", "s", T0, None))
    await env.commissions.open(A, "事", source_message_id="m")
    out = await env.service.overview(B)
    assert out == {"today": [], "waiting": [], "in_progress": [], "notifications": []}


async def test_projection_keeps_event_label(env: _Env) -> None:
    """外来内容的 Posted（标签 external）投影出的通知文档也是 external，不洗成 owner。"""
    async with env.storage.unit_of_work(A) as uow:
        uow.events.append("notify.NotificationPosted", {
            "notification_id": "n1", "kind": "info", "urgency": "normal", "title": "外来标题",
            "ref": None, "proactive": False, "outcome": "delivered", "at": T0},
            label=EXTERNAL_LABEL)
    await env.dispatcher.idle()
    doc = await env.storage.documents.get(A, "experience.notification", "n1")
    assert doc is not None and doc.label.trust == "external"
    assert doc.body["at"] == T0.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
