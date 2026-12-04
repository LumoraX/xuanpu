"""盯守处理器的测试台：内存存储、可拨的假时钟与定时、真闸门（第二版表、真规划器）、记通知。

``pump()`` 把新提交的事件按顺序交给 ``SilenceWatcher``（只给它订阅的类型），直到没有新事件——
相当于事件框架的一个处理器；``advance_to`` 拨钟、触发到点的定时再 ``pump``。门后执行不在这里
（集成用例另有组合根），所以「办了」的结果由用例自己 ``record``。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from server.contexts.governance import events as _events  # noqa: F401 —— 登记事件类型
from server.contexts.governance.application.gate_service import GovernedGate
from server.contexts.governance.silence.adapters.documents import (
    load_watch,
    save_settings,
    settings_or_default,
)
from server.contexts.governance.silence.application.deps import SilenceDeps
from server.contexts.governance.silence.application.planner import SettingsSilencePlanner
from server.contexts.governance.silence.application.watcher import SUBSCRIBED, SilenceWatcher
from server.contexts.governance.silence.domain.plan import SilenceLimits
from server.contexts.outbound import events as _outbound_events  # noqa: F401
from server.kernel.storage.memory import MemoryStorage
from server.kernel.workflow import events as _workflow_events  # noqa: F401
from tests.fakes.models import FakeBudget
from tests.fakes.notify import RecordingNotifier
from tests.fakes.owner import FakeOwnerProfiles
from tests.fakes.scheduler import FakeClock, FakeScheduler
from tests.fakes.scope import FakeScopeIssuer, scope_for
from tests.server.silence.fixtures import NOW, wait_request

if TYPE_CHECKING:
    from datetime import datetime

    from server.contexts.governance.silence.domain.settings import SilenceSettings
    from server.contexts.governance.silence.domain.watch import SilenceWatch
    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.gate.ports import GateDecision, GateRequest
    from server.kernel.notify.ports import Notification
    from server.kernel.scope import Scope

OWNER = scope_for("own_a")


@dataclass
class SilenceRig:
    """接好的一套。"""

    clock: FakeClock
    storage: MemoryStorage
    scheduler: FakeScheduler
    notifier: RecordingNotifier
    profiles: FakeOwnerProfiles
    gate: GovernedGate
    watcher: SilenceWatcher
    deps: SilenceDeps
    seen: int = 0
    extra: list[SilenceWatcher] = field(default_factory=list)

    async def decide(self, request: GateRequest | None = None, **kw: Any) -> GateDecision:
        """过一次闸（缺省是能等的邮件），再把事件交给处理器。"""
        decision = await self.gate.decide(request or wait_request(**kw))
        await self.pump()
        return decision

    async def events(self, type_: str | None = None) -> list[EventEnvelope]:
        """主人 A 的事件（可按类型筛）。"""
        found = await self.storage.read(OWNER)
        return [e for e in found if type_ is None or e.type == type_]

    async def pump(self) -> None:
        """把新事件按顺序交给处理器，直到没有新事件。"""
        while True:
            fresh = (await self.storage.read(OWNER, after_seq=self.seen))
            if not fresh:
                return
            for envelope in fresh:
                self.seen = envelope.seq
                if envelope.type in SUBSCRIBED:
                    await self.watcher(envelope)

    async def advance_to(self, when: datetime) -> None:
        """拨到 ``when``（触发到点的定时）再交给处理器。"""
        await self.clock.advance((when - self.clock.now).total_seconds())
        await self.pump()

    async def watch(self, decision_id: str) -> SilenceWatch:
        """读一份盯守（必须在）。"""
        found = await load_watch(self.storage.documents, OWNER, decision_id)
        assert found is not None
        return found.value

    def sent(self, kind: str | None = None) -> list[Notification]:
        """发给主人 A 的通知（可按种类筛）。"""
        return [n for owner, n, _ in self.notifier.sent
                if owner == "own_a" and (kind is None or n.kind == kind)]

    async def set_settings(self, settings: SilenceSettings) -> None:
        """直接写设置文档（覆盖已有的）。"""
        from server.contexts.governance.silence.adapters.documents import load_settings

        async with self.storage.unit_of_work(OWNER) as uow:
            old = await load_settings(uow.documents, OWNER)
            await save_settings(uow.documents, OWNER, settings,
                                version=None if old is None else old.version)


def make_rig(start: datetime = NOW, *, storage: Any = None,
             clock: FakeClock | None = None) -> SilenceRig:
    """造一套（缺省内存存储；给了 ``storage`` 就用它，Postgres 用例用同一只钟）。"""
    clock = clock or FakeClock(start)
    now = lambda: clock.now  # noqa: E731
    storage = storage or MemoryStorage(clock=now)
    issuer = FakeScopeIssuer()
    profiles = FakeOwnerProfiles(timezone="Asia/Shanghai")
    scheduler = FakeScheduler(clock, storage, issuer=issuer)
    notifier = RecordingNotifier(clock=clock, profiles=profiles)
    limits = SilenceLimits()

    async def settings(scope: Scope) -> SilenceSettings:
        """主人的设置（缺省 24 小时）。"""
        return await settings_or_default(storage.documents, scope, 24)

    planner = SettingsSilencePlanner(settings=settings, notifier=lambda: notifier,
                                     profiles=lambda: profiles, limits=limits)
    gate = GovernedGate(storage=lambda: storage, budget=lambda: FakeBudget(), clock=now,
                        silence=lambda: planner, table="v2")
    deps = SilenceDeps(storage=lambda: storage, gate=lambda: gate, notifier=lambda: notifier,
                       profiles=lambda: profiles, scheduler=lambda: scheduler,
                       issuer=lambda: issuer, settings=settings, limits=limits, clock=now)
    return SilenceRig(clock, storage, scheduler, notifier, profiles, gate,
                      SilenceWatcher(deps), deps)
