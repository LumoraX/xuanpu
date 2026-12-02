"""管家线的组合接线：全部真模块加补齐能收尾、进程内对话入口（L13 请求）、别线事件没登记时跳过。"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, cast

import pytest

import server.composition.steward as steward_composition
from server.composition import Composer, compose_all, import_event_modules, lane_modules
from server.contexts.steward.api import ConversationApi
from server.contexts.vault.api import VaultApi
from server.contexts.workshop.api import WorkshopApi
from server.kernel.commands import CommandBus
from server.kernel.errors import RuntimeUnavailableError
from server.kernel.events.ports import EventHandlerRegistry
from server.kernel.events.registry import UnknownEventType
from tests.fakes.composition import fake_ports
from tests.fakes.scope import scope_for
from tests.server.steward.composed import composed, config
from tests.server.steward.harness import model_reply
from tests.server.steward.turn_rig import answer, understand

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from server.kernel.events.envelope import EventEnvelope

FILLER = "tests.fakes.composition_filler"
MAIN_COMMANDS = {"steward.update_soul", "steward.reset_soul", "steward.set_butler_name",
                 "steward.set_outward_name", "steward.snooze_followup",
                 "steward.cancel_followup", "steward.dismiss_concern"}
WORKSHOP = ("workshop.JobAccepted", "workshop.JobBlocked", "workshop.JobFailed")


def test_all_lane_modules_compose_with_filler_including_steward() -> None:
    """全部真组合模块加补齐：收尾成功，对话入口已交出，七条命令进了总线，工作者登记了。"""
    composer = compose_all(config(), modules=[*lane_modules(), FILLER])
    assert "server.composition.steward" in lane_modules()
    assert ConversationApi in composer.ports()
    bus = cast("CommandBus", composer.port(CommandBus))
    assert MAIN_COMMANDS <= {f.command for f in bus.forms("zh")}
    assert "steward.turns" in composer.workers()
    assert {"steward.soul", "steward.profile", "steward.conversation_search"} <= set(
        composer.queries())
    assert "steward" in {e.name for e in composer.exportables()}


async def test_conversation_api_say_inprocess() -> None:
    """L13 的请求：进程内 ``say`` 等这一轮办完，交回 done、核对过的 claims 与 asks_owner。"""
    composer, w = composed(ack_window_seconds=0.1)
    w.model.script = [model_reply(understand()),
                      answer("报价单周三要交，要我提醒你吗？",
                             claims=[{"text": "报价单周三要交", "kind": "inference"}],
                             asks_owner=True)]
    api = cast("ConversationApi", composer.port(ConversationApi))
    async with composer.run():
        out = await api.say(scope_for("own_a"), "报价单的事", request_id="r1")
        assert await api.soul_is_default(scope_for("own_a"))
    assert out.state == "done"
    assert out.owner_message.text == "报价单的事"
    assert "我推测报价单周三要交" in out.reply.text
    assert [c.kind for c in out.claims] == ["inference"]
    assert out.asks_owner is True


class _SpyRegistry:
    """只记下登记了什么的事件处理器登记处。"""

    def __init__(self) -> None:
        """空记录。"""
        self.bound: list[tuple[str, str]] = []

    def on(self, type: str, handler: Callable[[EventEnvelope], Awaitable[None]], *,
           name: str) -> None:
        """记下（类型，处理器名）。"""
        self.bound.append((type, name))


def test_unregistered_foreign_events_skipped_with_warning(
        monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """工坊事件没登记（L9 还没并进来）：照样组合得起来，记 WARNING，不订阅；登记了的照常订阅。"""
    import_event_modules()
    real = steward_composition.registered

    def fake_registered(name: str) -> Any:
        """工坊的三个事件当作没登记。"""
        if name.startswith("workshop."):
            raise UnknownEventType(name)
        return real(name)

    monkeypatch.setattr(steward_composition, "registered", fake_registered)
    spy = _SpyRegistry()
    full = config()
    composer = Composer(full.v1, server=full)
    composer.provide(EventHandlerRegistry, spy)
    with caplog.at_level(logging.WARNING, logger=steward_composition.__name__):
        steward_composition.compose(composer)
    for port_type, impl in fake_ports().items():
        if port_type not in composer.ports():
            composer.provide(port_type, impl)
    composer.provide(steward_composition.OwnerInventory, composer.port(
        steward_composition.Storage))
    composer.finish()
    types = {t for t, _ in spy.bound}
    assert not types & set(WORKSHOP)
    assert {("workflow.TimerFired", "steward.brief"), ("notify.SettingsChanged", "steward.brief"),
            ("agenda.CommitmentDue", "steward.followups"),
            ("agenda.EventScheduled", "steward.followups"),
            ("steward.CommissionOverdue", "steward.followups")} <= set(spy.bound)
    warned = " ".join(r.getMessage() for r in caplog.records if r.levelno == logging.WARNING)
    assert all(name in warned for name in WORKSHOP)


def test_composes_without_vault_and_workshop() -> None:
    """资料库与工坊的真实现还没并进来：照样收尾，用到时抛 503 的平台错误而不是组合失败。"""
    import_event_modules()
    full = config()
    composer = Composer(full.v1, server=full)
    steward_composition.compose(composer)
    for port_type, impl in fake_ports().items():
        if port_type not in composer.ports() and port_type not in (VaultApi, WorkshopApi):
            composer.provide(port_type, impl)
    composer.provide(steward_composition.OwnerInventory, composer.port(
        steward_composition.Storage))
    composer.finish()
    assert ConversationApi in composer.ports()
    get = steward_composition._optional(composer, VaultApi, "资料库")
    with pytest.raises(RuntimeUnavailableError, match="资料库还没接上"):
        get()
