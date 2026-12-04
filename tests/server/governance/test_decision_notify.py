"""「等我」的通知（W3-0 契约稿第 3.3 节末；开工前评审 R5）：每个 ``DecisionRequested`` 恰好一条。

真闸门 ``GovernedGate(table="v2")`` 造判定，``RecordingNotifier`` 记下发出的通知；处理器直接拿事件信封
调（与事件框架投递时同一入口）。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest

import server.kernel.events.registry as event_registry
from server.composition import compose_all
from server.contexts.governance import events as _events  # noqa: F401 —— 登记事件类型
from server.contexts.governance.application.decision_notify import (
    DecisionNotices,
    DecisionWording,
)
from server.contexts.governance.application.gate_service import GovernedGate
from server.contexts.memory.events import AssertionForgotten
from server.kernel.config import ServerConfig
from server.kernel.gate.ports import (
    Counterparty,
    EffectClass,
    GateFacts,
    GateRequest,
    Origin,
    SilencePlan,
)
from server.kernel.gate.seal import SealKey
from server.kernel.notify.ports import Notifier
from server.kernel.scope import OWNER_LABEL, Actor
from server.kernel.storage.memory import MemoryStorage
from server.kernel.storage.ports import Storage
from tests.contracts.gate_suite import req
from tests.fakes.gate import FakeSilence
from tests.fakes.models import FakeBudget
from tests.fakes.notify import RecordingNotifier
from tests.fakes.owner import FakeOwnerProfiles
from tests.fakes.scheduler import FakeClock
from tests.fakes.scope import FakeScopeIssuer, scope_for

if TYPE_CHECKING:
    from server.contexts.governance.domain.models import Decision
    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.notify.ports import Notification
    from server.kernel.scope import Scope

T = datetime(2026, 12, 3, 9, 0, tzinfo=UTC)
PLAN = SilencePlan(wait_until=T + timedelta(hours=24), remind_at=T + timedelta(hours=22))
FACTS = GateFacts(counterparty=(Counterparty("c:zhou", "老周"),), content=("周五可以",),
                  channel="message")
BUTLER = scope_for("own_a", Actor("butler", "butler"))
OWNER = scope_for("own_a")
REQUESTED = "governance.DecisionRequested"
HANDLER = "governance.decision_notice"


class Wording:
    """脚本化的措辞扩展：交回给定的正文，记下被问到的判定。"""

    def __init__(self, text: str | None) -> None:
        """要交回的正文。"""
        self.text = text
        self.asked: list[tuple[str, str]] = []

    async def body(self, scope: Scope, decision: Decision, *, locale: str) -> str | None:
        """交回脚本里的正文。"""
        self.asked.append((decision.id, locale))
        return self.text


class BrokenNotifier(RecordingNotifier):
    """发通知就断线的通知器。"""

    async def notify(self, scope: Scope, notification: Notification) -> Any:
        """一律抛 ``ConnectionError``。"""
        raise ConnectionError("推送服务连不上")


class Rig:
    """真闸门、内存存储、记录通知器与处理器。"""

    def __init__(self, *, locale: str = "zh-CN", wordings: tuple[DecisionWording, ...] = (),
                 notifier: type[RecordingNotifier] = RecordingNotifier) -> None:
        """造齐。"""
        self.clock = FakeClock(T)
        now = lambda: self.clock.now  # noqa: E731
        self.storage = MemoryStorage(clock=now)
        self.gate = GovernedGate(storage=lambda: self.storage, budget=FakeBudget, clock=now,
                                 table="v2", silence=lambda: FakeSilence(PLAN),
                                 seal_key=SealKey())
        profiles = FakeOwnerProfiles(locale=locale)
        self.notifier = notifier(clock=self.clock, profiles=profiles)
        self.notices = DecisionNotices(
            storage=lambda: self.storage, notifier=lambda: self.notifier,
            profiles=lambda: profiles, wordings=lambda: wordings,
            issuer=FakeScopeIssuer)

    async def confirm(self) -> str:
        """一件等确认的（管家拟的对外消息，摘要「测试动作」）。"""
        decision = await self.gate.decide(GateRequest(
            scope=BUTLER, effect=EffectClass.OUTWARD, action="test.act", target="c:zhou",
            input_labels=(OWNER_LABEL,), origin=Origin.BUTLER_DRAFTED, summary="测试动作",
            change="create", facts=FACTS, on_silence="do", deferral_ref="dfr_1"))
        assert decision.verdict == "confirm"
        return decision.decision_id

    async def unknown(self) -> str:
        """一件放行后记了「结果不明」的。"""
        decision = await self.gate.decide(req(EffectClass.OWNER_DOMAIN, key="k1"))
        await self.gate.record(OWNER, decision.decision_id, outcome="unknown", receipt_ref=None)
        return decision.decision_id

    async def requested(self) -> list[EventEnvelope]:
        """主人 A 的全部 ``DecisionRequested`` 信封。"""
        return list(await self.storage.read(OWNER, types={REQUESTED}))

    async def deliver(self) -> None:
        """把每个 ``DecisionRequested`` 交给处理器。"""
        for envelope in await self.requested():
            await self.notices.on_requested(envelope)

    def sent(self) -> list[Notification]:
        """发出的通知。"""
        return [n for _, n, _ in self.notifier.sent]


async def test_confirm_notifies_once() -> None:
    """等确认的一件：恰好一条 ``decision`` 通知，打断、带判定号、不算主动、可合并。"""
    rig = Rig()
    decision_id = await rig.confirm()
    await rig.deliver()
    [note] = rig.sent()
    assert (note.kind, note.urgency, note.ref, note.proactive, note.merge) == (
        "decision", "interrupt", decision_id, False, True)
    assert (note.title, note.body) == ("等你定", "测试动作。这件等你定。")


async def test_unknown_outcome_notifies() -> None:
    """结果不明的一件：一条，正文说不确定办成没有。"""
    rig = Rig()
    decision_id = await rig.unknown()
    await rig.deliver()
    [note] = rig.sent()
    assert (note.ref, note.title) == (decision_id, "等你定")
    assert note.body == "测试动作：不确定办成没有，已停下等你看。"


@pytest.mark.parametrize(("texts", "expected"), [
    (("到 12月9日 15:00 你还没回，我就照这份发出去。",),
     "到 12月9日 15:00 你还没回，我就照这份发出去。"),
    ((None, "Y"), "Y"),
    ((None, None), "测试动作。这件等你定。"),
])
async def test_wording_extension_used(texts: tuple[str | None, ...], expected: str) -> None:
    """措辞扩展按登记先后，第一个交回非空的为准；都交回空用缺省正文。"""
    wordings = tuple(Wording(t) for t in texts)
    rig = Rig(wordings=wordings)
    decision_id = await rig.confirm()
    await rig.deliver()
    [note] = rig.sent()
    assert note.body == expected
    assert wordings[0].asked == [(decision_id, "zh-CN")]


async def test_wording_not_asked_for_unknown_outcome() -> None:
    """结果不明的正文不问措辞扩展。"""
    wording = Wording("不该用到")
    rig = Rig(wordings=(wording,))
    await rig.unknown()
    await rig.deliver()
    [note] = rig.sent()
    assert note.body == "测试动作：不确定办成没有，已停下等你看。"
    assert wording.asked == []


async def test_not_waiting_no_notice() -> None:
    """处理器跑之前主人已拍板：什么都不发。"""
    rig = Rig()
    decision_id = await rig.confirm()
    await rig.gate.resolve(OWNER, decision_id, approved=True)
    await rig.deliver()
    assert rig.sent() == []


async def test_english_locale() -> None:
    """主人语言是英文：标题与缺省正文用英文。"""
    rig = Rig(locale="en")
    await rig.confirm()
    await rig.deliver()
    [note] = rig.sent()
    assert (note.title, note.body) == ("Needs your decision",
                                       "测试动作. Waiting for your decision.")


async def test_english_unknown_outcome() -> None:
    """英文的结果不明正文。"""
    rig = Rig(locale="en")
    await rig.unknown()
    await rig.deliver()
    [note] = rig.sent()
    assert note.body == "测试动作: not sure it went through; stopped for you to check."


async def test_notifier_error_propagates() -> None:
    """通知器抛错：处理器照样往外抛，由事件框架退避重试。"""
    rig = Rig(notifier=BrokenNotifier)
    await rig.confirm()
    [envelope] = await rig.requested()
    with pytest.raises(ConnectionError):
        await rig.notices.on_requested(envelope)


def _config(*, v2: bool) -> ServerConfig:
    """第一版开、第二版按参数、久不回一段关着的配置。"""
    return ServerConfig.model_validate({
        "data_dir": "/var/lib/xuanpu", "root_key_hash": "a" * 64,
        "master_keys": {"k1": "a2tra2tra2tra2tra2tra2tra2tra2tra2tra2tra2s="},
        "primary_master_key": "k1", "v1": {"enabled": True},
        "v2": {"enabled": v2, "silence": {"enabled": False}}})


def _bindings(composer: object) -> list[str]:
    """订阅了 ``DecisionRequested`` 的处理器名。"""
    return [b.name for b in composer._events  # type: ignore[attr-defined]
            if b.type == REQUESTED]


@pytest.mark.parametrize("v2", [True, False])
async def test_registered_only_when_v2(monkeypatch: pytest.MonkeyPatch, v2: bool) -> None:
    """第二版开（久不回关着）：处理器已登记，一件 confirm 照发一条缺省正文；关着：不登记。"""
    monkeypatch.setitem(event_registry._REGISTRY, "memory.AssertionForgotten",
                        AssertionForgotten)
    composer = compose_all(_config(v2=v2),
                           modules=["server.composition.gate", "tests.fakes.composition_filler"])
    handlers = [b for b in composer._events if b.type == REQUESTED]  # type: ignore[attr-defined]
    assert ([b.name for b in handlers] == [HANDLER]) is v2
    if not v2:
        assert HANDLER not in _bindings(composer)
        return
    storage = composer.port(Storage)
    # 用组合根的存储另造一个第二版真闸门：本任务只登记处理器，组合根何时换第二版闸门不归这里测
    gate = GovernedGate(storage=lambda: storage, budget=FakeBudget, clock=lambda: T,
                        table="v2", silence=lambda: FakeSilence(PLAN), seal_key=SealKey())
    decision = await gate.decide(GateRequest(
        scope=BUTLER, effect=EffectClass.OUTWARD, action="test.act", target="c:zhou",
        input_labels=(OWNER_LABEL,), origin=Origin.BUTLER_DRAFTED, summary="测试动作",
        change="create", facts=FACTS, on_silence="do"))
    assert decision.verdict == "confirm"
    for envelope in await storage.read(OWNER, types={REQUESTED}):
        await handlers[0].handler(envelope)
    notifier = composer.port(Notifier)
    sent = [n for _, n, _ in notifier.sent]  # type: ignore[attr-defined]
    assert [(n.ref, n.body) for n in sent] == [(decision.decision_id, "测试动作。这件等你定。")]
