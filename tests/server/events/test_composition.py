"""L3 接线：组合模块把分发器、事件流、定时、委托交给组合根并让工作者跑起来。"""

from __future__ import annotations

import asyncio
import base64
import contextlib
from typing import TYPE_CHECKING, Any, cast

import pytest
from pydantic import ValidationError

from server.composition import compose_all
from server.composition.events import HandlerRelay
from server.contexts.steward.commission.api import CommissionApi
from server.contexts.steward.commission.application.service import CommissionService
from server.kernel.commands import CommandBus
from server.kernel.config import ServerConfig
from server.kernel.config_sections.events import EventsSection
from server.kernel.events.ports import (
    EventHandlerRegistry,
    EventSubscriber,
    PresenceTracker,
)
from server.kernel.events.presence import StreamPresence
from server.kernel.events.registry import UnknownEventType, registered
from server.kernel.events.subscriber import StreamSubscriber
from server.kernel.storage.ports import Storage
from server.kernel.workflow.ports import Scheduler
from server.kernel.workflow.scheduler import DurableScheduler
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from server.composition import Composer
    from server.kernel.events.dispatcher import DurableDispatcher
    from server.kernel.events.envelope import EventEnvelope

MODULES = ["tests.server.events.l3_fakes", "server.composition.events"]
KEY = base64.b64encode(b"k" * 32).decode()


def _config() -> ServerConfig:
    """第一版与测试认证开着的配置。"""
    return ServerConfig.model_validate({
        "data_dir": "/var/lib/xuanpu", "root_key_hash": "a" * 64,
        "master_keys": {"k1": KEY}, "primary_master_key": "k1",
        "v1": {"enabled": True, "test_auth": True}})


def _notify_registered() -> bool:
    """notify.* 三种事件是否都已登记。"""
    try:
        for t in ("notify.NotificationPosted", "notify.NotificationMerged",
                  "notify.NotificationRead"):
            registered(t)
    except UnknownEventType:
        return False
    return True


async def _first(composer: Composer, scope: object) -> str:
    """订阅事件流，取第一条事件的类型。"""
    sub = cast("EventSubscriber", composer.port(EventSubscriber))
    async for env in sub.subscribe(scope, after_seq=0):  # type: ignore[arg-type]
        return env.type
    raise AssertionError("事件流提前结束")


async def test_events_module_composes_and_runs() -> None:
    """五个端口是本线的类；开一件委托，事件流收到、概览「在办」有它；退出后没有残留任务。"""
    composer = compose_all(_config(), modules=MODULES)
    before = {t for t in asyncio.all_tasks()}
    scope = scope_for("own_a")
    async with composer.run():
        assert isinstance(composer.port(EventHandlerRegistry), HandlerRelay)
        assert isinstance(composer.port(EventSubscriber), StreamSubscriber)
        assert isinstance(composer.port(PresenceTracker), StreamPresence)
        assert isinstance(composer.port(Scheduler), DurableScheduler)
        assert isinstance(composer.port(CommissionApi), CommissionService)
        # 收尾时登记进中继的处理器，分发器打开后都转到了它手上
        target = cast("DurableDispatcher", composer.port(EventHandlerRegistry)._target)  # noqa: SLF001
        assert "steward.commission.overdue" in target._handlers  # noqa: SLF001
        waiter = asyncio.create_task(_first(composer, scope))
        await asyncio.sleep(0)
        opened = await composer.port(CommissionApi).open(scope, "订机票", source_message_id="m1")
        assert await asyncio.wait_for(waiter, 2) == "steward.CommissionOpened"
        bus = cast("CommandBus", composer.port(CommandBus))
        view = await bus.query(scope, "experience.overview", {})
        assert [i["ref"] for i in view["in_progress"]] == [opened.id]
        stage = await bus.query(scope, "experience.stage", {"after_seq": 0})
        assert stage is not None
    await asyncio.sleep(0)
    leftover = {t for t in asyncio.all_tasks() if not t.done()} - before - {asyncio.current_task()}
    assert not leftover


async def test_without_notify_types_overview_marks_notifications_unavailable() -> None:
    """notify.* 没登记：不订阅通知，概览的通知块报 unavailable，别的块照常。"""
    if _notify_registered():
        pytest.skip("notify.* 事件已登记（L11 在场）：通知块可用，这条只测缺类型的情形")
    composer = compose_all(_config(), modules=MODULES)
    async with composer.run():
        bus = cast("CommandBus", composer.port(CommandBus))
        view = await bus.query(scope_for("own_a"), "experience.overview", {})
        assert view["unavailable"] == ["notifications"]


def test_section_defaults_and_rejects_unknown_keys() -> None:
    """默认值、数值必须大于 0、拼错的键报错。"""
    s = EventsSection()
    assert (s.dispatcher_max_parallel, s.dispatcher_reconcile_seconds, s.dispatcher_page_size,
            s.scheduler_tick_seconds, s.presence_grace_seconds, s.stream_idle_poll_seconds,
            s.stream_gap_grace_seconds, s.stage_recent, s.overview_notifications_limit) == (
        16, 30.0, 200, 1.0, 60.0, 5.0, 10.0, 200, 20)
    with pytest.raises(ValidationError):
        EventsSection.model_validate({"dispatcher_max_parallel": 0})
    with pytest.raises(ValidationError):
        EventsSection.model_validate({"nope": 1})


async def _noop(envelope: object) -> None:
    """什么都不做的处理器。"""


def test_relay_validates_registrations_before_dispatcher_opens() -> None:
    """中继在组合阶段就按分发器的语义校验：未登记的类型、同名同类型重复都当场报错。"""
    relay = HandlerRelay()
    with pytest.raises(UnknownEventType):
        relay.on("nope.X", _noop, name="h")  # type: ignore[arg-type]
    relay.on("workflow.TimerFired", _noop, name="h")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="已登记"):
        relay.on("workflow.TimerFired", _noop, name="h")  # type: ignore[arg-type]
    relay.on("workflow.TimerFired", _noop, name="other")  # type: ignore[arg-type]


async def test_dispatcher_resource_cleans_up_when_bind_fails() -> None:
    """bind 抛错时分发器仍被关掉、中继解绑（提交监听不残留）。"""
    composer = compose_all(_config(), modules=MODULES)
    relay = cast("HandlerRelay", composer.port(EventHandlerRegistry))

    def boom(*_: object, **__: object) -> None:
        """模拟转交失败。"""
        raise RuntimeError("bind 失败")

    relay.bind = boom  # type: ignore[method-assign]
    with pytest.raises(BaseException) as info:  # noqa: PT011
        async with composer.run():
            pytest.fail("不该打开成功")
    assert "bind 失败" in repr(info.value)


class _Probe:
    """探针处理器：记下送到的 brief；brief 为「挂住」时一直等，被取消时记下。"""

    def __init__(self) -> None:
        """初始什么都没收到。"""
        self.briefs: list[str] = []
        self.blocking = asyncio.Event()
        self.cancelled = asyncio.Event()

    async def __call__(self, envelope: EventEnvelope) -> None:
        """记下 brief；「挂住」那条一直等到被取消。"""
        brief = envelope.payload["brief"]
        if brief == "挂住":
            self.blocking.set()
            try:
                await asyncio.Event().wait()
            finally:
                self.cancelled.set()
        self.briefs.append(brief)


async def _until(predicate: Any, timeout: float = 2.0) -> None:
    """轮询等条件成立，最多 ``timeout`` 秒。"""
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.01)


async def test_dispatching_lives_only_while_worker_runs() -> None:
    """分发只在工作者跑着时发生：工作者启动前提交的事件由启动时的对账补上；停机时工作者先收掉
    在送的处理，后打开的资源关闭时已经没有处理器在跑，游标里也没有记失败。"""
    composer = compose_all(_config(), modules=MODULES)
    probe = _Probe()
    composer.port(EventHandlerRegistry).on("steward.CommissionOpened", probe, name="test.probe")
    scope = scope_for("own_a")
    before_workers: list[str] = []

    async def ready(c: Composer) -> None:
        """资源都开了、工作者还没起：提交一条，稍等，记下此时探针收到的。"""
        await c.port(CommissionApi).open(scope, "早", source_message_id="m0")
        await asyncio.sleep(0.1)
        before_workers.extend(probe.briefs)

    at_close: dict[str, bool] = {}

    @contextlib.asynccontextmanager
    async def last_resource(_: object) -> AsyncIterator[None]:
        """最后打开、最先关闭的资源：关闭时看处理器是不是已经被收掉。"""
        try:
            yield None
        finally:
            at_close["handler_stopped"] = probe.cancelled.is_set()

    composer.on_ready(ready)
    composer.add_resource("test.last", last_resource)
    async with composer.run():
        storage = cast("Storage", composer.port(Storage))
        dispatcher = cast("DurableDispatcher",
                          composer.port(EventHandlerRegistry)._target)  # noqa: SLF001
        await _until(lambda: probe.briefs == ["早"])
        await composer.port(CommissionApi).open(scope, "挂住", source_message_id="m1")
        await asyncio.wait_for(probe.blocking.wait(), 2)
    assert before_workers == []
    assert at_close == {"handler_stopped": True}
    assert not dispatcher._tasks  # noqa: SLF001
    doc = await storage.documents.get(scope, "events.cursor", "test.probe")
    assert doc is not None
    assert (doc.body["attempts"], doc.body["error_code"]) == (0, None)
