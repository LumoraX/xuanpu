"""推送测试的共用夹具：一套接好推送的通知线（真 ``OwnerNotifier``、真投递处理器、``WebPush``），
假推送服务用 ``httpx.MockTransport``，时钟起点 2026-12-08T15:00:00+08:00（N6 设计稿第 6.1 节）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest

from server.kernel.config_sections.v2_push import PushSection
from server.kernel.notify import events as _events  # noqa: F401 —— 导入即登记 notify.*
from server.kernel.notify.channels import Channels
from server.kernel.notify.delivery import DeliveryHandler
from server.kernel.notify.notifier import OwnerNotifier
from server.kernel.notify.ports import Notification
from server.kernel.notify.push.service import WebPush
from server.kernel.storage.memory import MemoryStorage
from tests.fakes.events import FakePresence
from tests.fakes.gate import TableGate
from tests.fakes.models import FakeBudget
from tests.fakes.owner import FakeOwnerProfiles
from tests.fakes.scheduler import FakeClock, FakeScheduler
from tests.fakes.scope import FakeScopeIssuer, scope_for
from tests.fakes.secrets import MemorySecretVault
from tests.fakes.sources import FakeSourceDirectory
from tests.server.notify.push.browsers import Browser, PushService
from tests.server.notify.test_delivery import FakeTransport

if TYPE_CHECKING:
    import httpx

    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.scope import Scope

START = datetime(2026, 12, 8, 7, tzinfo=UTC)
"""上海时间 2026-12-08 15:00。"""
A = scope_for("own_a")
B = scope_for("own_b")
FCM = "https://fcm.googleapis.com/fcm/send/"
MOZ = "https://updates.push.services.mozilla.com/wpush/v2/"


async def public_resolver(host: str, port: int) -> list[str]:
    """假解析：一律公网地址。"""
    return ["142.250.1.1"]


@dataclass
class PushWorld:
    """接好推送的通知线与它周围的假实现。"""

    clock: FakeClock
    storage: Any
    profiles: FakeOwnerProfiles
    presence: FakePresence
    scheduler: FakeScheduler
    service: PushService
    push: WebPush
    notifier: OwnerNotifier
    handler: DeliveryHandler
    gate: TableGate
    mail: FakeTransport
    vault: MemorySecretVault
    seen: dict[str, int] = field(default_factory=dict)

    async def pump(self, scope: Scope = A) -> None:
        """把这位主人新到点的 ``workflow.TimerFired`` 交给投递处理器。"""
        after = self.seen.get(scope.owner_id, 0)
        fired: list[EventEnvelope] = await self.storage.read(
            scope, after_seq=after, types={"workflow.TimerFired"})
        for envelope in fired:
            self.seen[scope.owner_id] = envelope.seq
            await self.handler(envelope)

    async def advance(self, seconds: float, scope: Scope = A) -> None:
        """推进时间并交出到点的。"""
        await self.clock.advance(seconds)
        await self.pump(scope)

    async def subscribe(self, endpoint: str, scope: Scope = A) -> tuple[Browser, str]:
        """登记一台浏览器，交回浏览器与订阅号。"""
        browser = Browser(endpoint)
        got = await self.push.subscriptions.register(
            scope, endpoint=endpoint, p256dh=browser.p256dh, auth=browser.auth,
            ua_hint="Chrome on Mac")
        return browser, got.subscription_id

    async def events(self, type: str, scope: Scope = A) -> list[dict[str, Any]]:
        """某类事件的载荷。"""
        return [e.payload for e in await self.storage.read(scope, types={type})]

    async def doc(self, collection: str, id: str, scope: Scope = A) -> dict[str, Any]:
        """取一条文档正文。"""
        found = await self.storage.documents.get(scope, collection, id)
        assert found is not None, f"{collection}/{id} 不存在"
        return found.body


async def build_push_world(*, section: PushSection | None = None, email: bool = False,
                           transport: httpx.AsyncBaseTransport | None = None,
                           storage: Any = None, clock: FakeClock | None = None) -> PushWorld:
    """造一套接好推送的世界：A 在上海（离线），B 在纽约；默认不配发信、内存存储（Postgres 用例给 ``storage``）。"""
    clock = clock or FakeClock(START)
    storage = storage or MemoryStorage(clock=lambda: clock.now)
    profiles = FakeOwnerProfiles()
    profiles.set("own_a", email="a@example.com")
    profiles.set("own_b", email="b@example.com", timezone="America/New_York")
    presence = FakePresence()
    scheduler = FakeScheduler(clock, storage)
    service = PushService()
    push = WebPush(storage=storage, section=section or PushSection(),
                   subject="mailto:ops@example.com", profiles=profiles, now=lambda: clock.now,
                   transport=transport or service.transport(), resolve=public_resolver)
    vault = MemorySecretVault()
    await push.ensure_keys(vault)
    sources = FakeSourceDirectory()
    budget = FakeBudget()
    notifier = OwnerNotifier(storage=storage, profiles=profiles, budget=budget,
                             presence=presence, scheduler=scheduler, sources=sources,
                             email_configured=email, now=lambda: clock.now, push=push)
    mail = FakeTransport()
    channels = Channels(profiles=profiles, transport=mail if email else None,
                        from_address="noreply@xuanpu.example" if email else None,
                        sources=sources, public_base_url="https://xuanpu.example/", push=push)
    gate = TableGate(budget, table="v2", clock=lambda: clock.now)
    handler = DeliveryHandler(storage=storage, issuer=FakeScopeIssuer(), gate=gate,
                              presence=presence, profiles=profiles, scheduler=scheduler,
                              channels=channels, now=lambda: clock.now)
    return PushWorld(clock, storage, profiles, presence, scheduler, service, push, notifier,
                     handler, gate, mail, vault)


def note(kind: str = "decision", *, ref: str | None = "dec_1", proactive: bool = False,
         urgency: str = "interrupt", title: str = "老张的合同",
         body: str = "给老张 13812345678 打电话", merge: bool = True) -> Notification:
    """造一条通知（缺省是等主人定的事）。"""
    return Notification(kind=kind, urgency=urgency, title=title, body=body,  # type: ignore[arg-type]
                        ref=ref, proactive=proactive, merge=merge)


@pytest.fixture
async def pw() -> PushWorld:
    """缺省的推送世界。"""
    return await build_push_world()
