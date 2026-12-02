"""投递处理器测试（L11 设计稿第 6 节验收 2、8、9 与审查重点 2、3）。

不经分发器：``Pump`` 读出新的 ``workflow.TimerFired`` 逐条交给处理器，等同于至少一次的分发；
要模拟重投时把同一条再交一次。
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import pytest

from server.kernel.gate.ports import EffectClass, GateDecision
from server.kernel.notify.channels import Channels
from server.kernel.notify.delivery import DeliveryHandler
from server.kernel.notify.email import DeliveryError
from server.kernel.notify.notifier import DELIVERY, NOTIFICATION
from tests.fakes.gate import TableGate
from tests.fakes.scheduler import FakeScheduler
from tests.fakes.scope import FakeScopeIssuer
from tests.fakes.sources import FakeSelfMessenger
from tests.server.notify.conftest import HOUR, A, build_world
from tests.server.notify.test_notifier import note

if TYPE_CHECKING:
    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.gate.ports import GateRequest
    from server.kernel.scope import Scope
    from tests.server.notify.conftest import World


class FakeTransport:
    """记下发出的信；``errors`` 里按次序抛出（用完就成功）。"""

    def __init__(self, errors: list[BaseException] | None = None) -> None:
        """可选的依次抛出的异常。"""
        self.sent: list[dict[str, str]] = []
        self.calls = 0
        self.errors = list(errors or [])

    async def send(self, *, to: str, subject: str, text: str, message_id: str) -> None:
        """记一次调用；有待抛的异常就抛。"""
        self.calls += 1
        if self.errors:
            raise self.errors.pop(0)
        self.sent.append({"to": to, "subject": subject, "text": text, "message_id": message_id})


class DenyGate(TableGate):
    """什么都不放行的闸门。"""

    async def decide(self, request: GateRequest) -> GateDecision:
        """一律 deny。"""
        decision = await super().decide(request)
        self.decisions[decision.decision_id].verdict = "deny"
        return GateDecision("deny", "测试里一律不放行", decision.decision_id)


class Pump:
    """把新到点的事件交给处理器，记下交过的。"""

    def __init__(self, world: World, handler: DeliveryHandler) -> None:
        """记下世界与处理器。"""
        self.world = world
        self.handler = handler
        self.seen: dict[str, int] = {}
        self.fired: list[EventEnvelope] = []

    async def __call__(self, scope: Scope = A) -> None:
        """交出这位主人新到的 ``workflow.TimerFired``（处理时又排的，下一轮再交）。"""
        after = self.seen.get(scope.owner_id, 0)
        for envelope in await self.world.storage.read(scope, after_seq=after,
                                                     types={"workflow.TimerFired"}):
            self.seen[scope.owner_id] = envelope.seq
            self.fired.append(envelope)
            await self.handler(envelope)

    async def advance(self, seconds: float, scope: Scope = A) -> None:
        """推进时间并交出到点的。"""
        await self.world.clock.advance(seconds)
        await self(scope)


def make_handler(world: World, *, gate: TableGate | None = None,
                 transport: FakeTransport | None = None,
                 scheduler: FakeScheduler | None = None) -> tuple[DeliveryHandler, TableGate,
                                                                  FakeTransport]:
    """造处理器：表闸门、记录型传输、真渠道。"""
    gate = gate or TableGate(world.budget)
    transport = transport or FakeTransport()
    channels = Channels(profiles=world.profiles, transport=transport,
                        from_address="noreply@xuanpu.example", sources=world.sources,
                        public_base_url="https://xuanpu.example/")
    handler = DeliveryHandler(storage=world.storage, issuer=FakeScopeIssuer(), gate=gate,
                              presence=world.presence, profiles=world.profiles,
                              scheduler=scheduler or world.scheduler, channels=channels,
                              now=lambda: world.clock.now)
    return handler, gate, transport


@pytest.fixture
def setup(world: World) -> tuple[World, Pump, TableGate, FakeTransport]:
    """世界、泵、闸门与传输。"""
    handler, gate, transport = make_handler(world)
    return world, Pump(world, handler), gate, transport


async def test_offline_interrupt_sends_exactly_one_mail(
        setup: tuple[World, Pump, TableGate, FakeTransport]) -> None:
    """验收 8：离线时一条打断恰好一封，发给主人邮箱，闸门收到 OUTWARD / self，留痕 done。"""
    world, pump, gate, transport = setup
    outcome = await world.notifier.notify(A, note("concern", title="撞车了"))
    await pump.advance(0)
    assert [m["to"] for m in transport.sent] == ["a@example.com"]
    assert transport.sent[0]["subject"] == "玄圃：撞车了"
    assert transport.sent[0]["message_id"] == f"<{outcome.notification_id}.email@xuanpu.example>"
    (record,) = gate.decisions.values()
    assert (record.request.effect, record.request.target, record.outcome) == (
        EffectClass.OUTWARD, "self", "done")
    finished = await world.events(A, "notify.DeliveryFinished")
    assert finished == [{"notification_id": outcome.notification_id, "channel": "email",
                         "outcome": "done", "error_code": None}]
    body = await world.doc(A, NOTIFICATION, outcome.notification_id)
    assert body["email"] == "done"
    await pump.handler(pump.fired[0])  # 重投：已收口，不再发
    assert len(transport.sent) == 1


async def test_online_at_fire_skips(setup: tuple[World, Pump, TableGate, FakeTransport]) -> None:
    """排上之后主人回来了：到点不发，标 skipped，不发 DeliveryFinished。"""
    world, pump, gate, transport = setup
    outcome = await world.notifier.notify(A, note("concern"))
    world.presence.connect("own_a", world.clock.now)
    await pump.advance(0)
    assert transport.sent == [] and gate.decisions == {}
    delivery = await world.doc(A, DELIVERY, f"{outcome.notification_id}:email")
    assert delivery["state"] == "skipped"
    assert await world.events(A, "notify.DeliveryFinished") == []


async def test_read_before_fire_skips(setup: tuple[World, Pump, TableGate, FakeTransport]) -> None:
    """排上之后主人在别处看过了：不发。"""
    world, pump, _gate, transport = setup
    outcome = await world.notifier.notify(A, note("concern"))
    await world.inbox.mark_read(A, [outcome.notification_id])
    await pump.advance(0)
    assert transport.sent == []


async def test_retryable_errors_try_five_times(world: World) -> None:
    """可重试的错误按 1、5、30 分钟、2 小时重排，共 5 次，最后 failed。"""
    errors: list[BaseException] = [DeliveryError("unavailable", retryable=True)
                                   for _ in range(5)]
    handler, gate, transport = make_handler(world, transport=FakeTransport(errors))
    pump = Pump(world, handler)
    outcome = await world.notifier.notify(A, note("concern"))
    await pump.advance(0)
    for wait in (60, 300, 1800):
        await pump.advance(wait - 1)
        assert transport.calls == {60: 1, 300: 2, 1800: 3}[wait]
        await pump.advance(1)
    await pump.advance(7200)
    assert transport.calls == 5
    delivery = await world.doc(A, DELIVERY, f"{outcome.notification_id}:email")
    assert (delivery["state"], delivery["attempts"], delivery["error_code"]) == (
        "failed", 5, "unavailable")
    assert [r.outcome for r in gate.decisions.values()] == ["failed"] * 5
    assert await world.scheduler.pending(A) == []


async def test_stale_redelivery_during_backoff_waits(world: World) -> None:
    """退避期间旧的到点事件被重投：不提前重发。"""
    errors: list[BaseException] = [DeliveryError("temporary", retryable=True)]
    handler, _gate, transport = make_handler(world, transport=FakeTransport(errors))
    pump = Pump(world, handler)
    await world.notifier.notify(A, note("concern"))
    await pump.advance(0)
    await handler(pump.fired[0])
    assert transport.calls == 1
    await pump.advance(60)
    assert (transport.calls, len(transport.sent)) == (2, 1)


async def test_non_retryable_fails_once(world: World) -> None:
    """不可重试的错误：只试一次，failed 带错误码。"""
    errors: list[BaseException] = [DeliveryError("rejected", retryable=False)]
    handler, _gate, transport = make_handler(world, transport=FakeTransport(errors))
    pump = Pump(world, handler)
    outcome = await world.notifier.notify(A, note("concern"))
    await pump.advance(0)
    await pump.advance(7200)
    assert transport.calls == 1
    finished = await world.events(A, "notify.DeliveryFinished")
    assert [(f["outcome"], f["error_code"]) for f in finished] == [("failed", "rejected")]
    body = await world.doc(A, NOTIFICATION, outcome.notification_id)
    assert body["email"] == "failed"


async def test_redelivery_after_sending_marks_unknown(world: World) -> None:
    """审查重点 3：发到一半被取消（停机），重投时不再发，标 unknown 并留痕 unknown。"""
    errors: list[BaseException] = [asyncio.CancelledError()]
    handler, gate, transport = make_handler(world, transport=FakeTransport(errors))
    pump = Pump(world, handler)
    outcome = await world.notifier.notify(A, note("concern"))
    with pytest.raises(asyncio.CancelledError):
        await pump.advance(0)
    restarted, _, _ = make_handler(world, gate=gate, transport=transport)
    await restarted(pump.fired[0])
    assert transport.calls == 1 and transport.sent == []
    delivery = await world.doc(A, DELIVERY, f"{outcome.notification_id}:email")
    assert delivery["state"] == "unknown"
    assert [r.outcome for r in gate.decisions.values()] == ["unknown"]
    finished = await world.events(A, "notify.DeliveryFinished")
    assert finished[0]["outcome"] == "unknown"


async def test_unexpected_error_is_unknown_not_resent(world: World) -> None:
    """不认识的异常：按结果不明收口，不重发。"""
    errors: list[BaseException] = [RuntimeError("boom")]
    handler, _gate, transport = make_handler(world, transport=FakeTransport(errors))
    pump = Pump(world, handler)
    outcome = await world.notifier.notify(A, note("concern"))
    await pump.advance(0)
    await pump.advance(7200)
    assert transport.calls == 1
    delivery = await world.doc(A, DELIVERY, f"{outcome.notification_id}:email")
    assert (delivery["state"], delivery["error_code"]) == ("unknown", "unexpected")


async def test_timer_while_stopped_sends_once_on_restart(world: World) -> None:
    """验收 9：定时器在进程停着时到点，起来后只发 1 封。"""
    world.scheduler.close()  # 停机
    await world.notifier.notify(A, note("concern"))
    await world.clock.advance(2 * HOUR)
    restarted_scheduler = FakeScheduler(world.clock, world.storage)
    handler, _gate, transport = make_handler(world, scheduler=restarted_scheduler)
    pump = Pump(world, handler)
    assert await restarted_scheduler.fire_due() == 1
    await pump()
    await pump.advance(HOUR)
    assert len(transport.sent) == 1


async def test_quiet_end_combines_three_exempt(
        setup: tuple[World, Pump, TableGate, FakeTransport]) -> None:
    """验收 9：23:00 离线来 3 条豁免的，08:00 合成一封；先读了的那条不列。"""
    world, pump, _gate, transport = setup
    await pump.advance(13 * HOUR)  # 上海 23:00
    ids = [(await world.notifier.notify(A, note(kind, proactive=False, ref=ref,
                                                title=f"{kind}-标题"))).notification_id
           for kind, ref in (("decision", "d1"), ("result", "c1"), ("follow_up", "c2"))]
    await pump.advance(8 * HOUR + 59 * 60)  # 07:59：还没到
    assert transport.sent == []
    await pump.advance(60)  # 08:00
    assert len(transport.sent) == 1
    assert transport.sent[0]["subject"] == "玄圃：静默时段里有 3 件事"
    finished = await world.events(A, "notify.DeliveryFinished")
    assert finished[0]["notification_id"] == "quiet-20261202:email"
    for nid in ids:
        assert (await world.doc(A, NOTIFICATION, nid))["email"] == "done"


async def test_quiet_end_skips_read(setup: tuple[World, Pump, TableGate, FakeTransport]) -> None:
    """合并邮件只列还没读的。"""
    world, pump, _gate, transport = setup
    await pump.advance(13 * HOUR)
    first = await world.notifier.notify(A, note("decision", proactive=False, ref="d1"))
    await world.notifier.notify(A, note("result", proactive=False, ref="c1", title="回报"))
    await world.inbox.mark_read(A, [first.notification_id])
    await pump.advance(9 * HOUR)
    assert transport.sent[0]["subject"] == "玄圃：回报"


@pytest.mark.parametrize("local_hours", [13.5, 21.0])  # 上海 23:30、次日 07:00
async def test_brief_offline_sends_mail_even_in_quiet(
        setup: tuple[World, Pump, TableGate, FakeTransport], local_hours: float) -> None:
    """验收 2：静默时段里的晨报照常送达，离线发 1 封，不占名额。"""
    world, pump, _gate, transport = setup
    await pump.advance(local_hours * HOUR)
    outcome = await world.notifier.notify(A, note("brief", urgency="digest", title="晨报"))
    assert outcome.status == "delivered"
    await pump.advance(0)
    assert [m["subject"] for m in transport.sent] == ["玄圃：晨报"]
    assert await world.notifier.remaining_today(A) == 3


async def test_self_message_channel(world: World) -> None:
    """接了飞书并打开：同时发到主人自己的飞书，闸门动作是 notify.send_self_message。"""
    messenger = FakeSelfMessenger()
    world.sources.connect("own_a", "self_message", messenger)
    prefs = await world.notifier.preferences.get(A)
    await world.notifier.preferences.replace(A, prefs.model_copy(
        update={"self_message_enabled": True, "email_enabled": False}))
    handler, gate, transport = make_handler(world)
    pump = Pump(world, handler)
    await world.notifier.notify(A, note("concern", title="飞书"))
    await pump.advance(0)
    assert transport.sent == []
    assert len(messenger.sent) == 1 and messenger.sent[0][1].startswith("玄圃：飞书")
    assert [r.request.action for r in gate.decisions.values()] == ["notify.send_self_message"]


async def test_gate_denied_marks_failed(world: World) -> None:
    """闸门不放行：不发，failed / gate_denied。"""
    handler, _gate, transport = make_handler(world, gate=DenyGate(world.budget))
    pump = Pump(world, handler)
    outcome = await world.notifier.notify(A, note("concern"))
    await pump.advance(0)
    assert transport.calls == 0
    delivery = await world.doc(A, DELIVERY, f"{outcome.notification_id}:email")
    assert (delivery["state"], delivery["error_code"]) == ("failed", "gate_denied")


async def test_reconcile_reschedules_orphaned_delivery(
        setup: tuple[World, Pump, TableGate, FakeTransport]) -> None:
    """审查重点 2：提交了投递记录却没排上定时器，启动对账补排后发出。"""
    world, pump, _gate, transport = setup
    outcome = await world.notifier.notify(A, note("decision", proactive=False, ref="d1"))
    await world.scheduler.cancel(A, key=f"notify.deliver:{outcome.notification_id}:email")
    assert await pump.handler.reconcile() == 1
    await pump.advance(0)
    assert len(transport.sent) == 1


async def test_reconcile_reschedules_quiet_batch(
        setup: tuple[World, Pump, TableGate, FakeTransport]) -> None:
    """等静默结束的通知丢了批量定时器：对账按批补排一个。"""
    world, pump, _gate, transport = setup
    await pump.advance(13 * HOUR)
    for ref in ("d1", "d2"):
        await world.notifier.notify(A, note("decision", proactive=False, ref=ref))
    await world.scheduler.cancel(A, key="notify.deliver:quiet-20261202:email")
    assert await pump.handler.reconcile() == 1
    await pump.advance(9 * HOUR)
    assert len(transport.sent) == 1


async def test_missing_delivery_is_ignored(
        setup: tuple[World, Pump, TableGate, FakeTransport]) -> None:
    """到点时投递记录不存在（通知事务回滚了）：什么都不做。"""
    world, pump, _gate, transport = setup
    await world.scheduler.schedule(A, key="notify.deliver:ntf_x:email", at=world.clock.now,
                                   topic="notify.deliver", payload={"delivery_id": "ntf_x:email"})
    await pump.advance(0)
    assert transport.calls == 0


async def test_no_smtp_email_unavailable() -> None:
    """没配发信：email_available 为假，notify 不抛、不排定时。"""
    world = build_world(email_configured=False)
    assert await world.notifier.email_available(A) is False
    assert (await world.notifier.notify(A, note("concern"))).status == "delivered"
    assert await world.scheduler.pending(A) == []


async def test_channel_not_ready_fails(world: World) -> None:
    """排上之后主人删了邮箱：failed / no_address，不过闸。"""
    handler, gate, _transport = make_handler(world)
    pump = Pump(world, handler)
    await world.notifier.notify(A, note("concern"))
    world.profiles.set("own_a", email=None)
    await pump.advance(0)
    assert gate.decisions == {}
    finished = await world.events(A, "notify.DeliveryFinished")
    assert [(f["outcome"], f["error_code"]) for f in finished] == [("failed", "no_address")]
