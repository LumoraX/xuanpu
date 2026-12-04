"""``SettingsSilencePlanner``：过 W3-0 的 ``SilenceContract``，另查只读设置文档、不写（第 6.1 节第 1、2 条）。"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from server.contexts.governance.silence.adapters.documents import (
    SETTINGS,
    WATCHES,
    save_settings,
    settings_or_default,
)
from server.contexts.governance.silence.application.planner import SettingsSilencePlanner
from server.contexts.governance.silence.domain.plan import SilenceLimits
from server.contexts.governance.silence.domain.settings import SilenceSettings
from server.kernel.storage.memory import MemoryStorage
from tests.contracts.silence_suite import SETTINGS as NOTIFY_SETTINGS
from tests.contracts.silence_suite import SilenceContract
from tests.fakes.notify import RecordingNotifier
from tests.fakes.owner import FakeOwnerProfiles
from tests.fakes.scheduler import FakeClock
from tests.server.silence.fixtures import NOW, sh, wait_request

if TYPE_CHECKING:
    from server.kernel.notify.ports import NotifySettings
    from server.kernel.owner.ports import OwnerProfiles
    from server.kernel.scope import Scope


def planner_for(clock: FakeClock, notify: NotifySettings, profiles: OwnerProfiles,
                settings: SilenceSettings) -> SettingsSilencePlanner:
    """固定设置的规划器。"""
    async def read(scope: Scope) -> SilenceSettings:
        """固定的设置。"""
        return settings

    notifier = RecordingNotifier(notify, clock=clock, profiles=profiles)
    return SettingsSilencePlanner(settings=read, notifier=lambda: notifier,
                                  profiles=lambda: profiles, limits=SilenceLimits())


class TestSettingsSilencePlanner(SilenceContract):
    """真实现过契约。"""

    def make_planner(self, clock: FakeClock, settings: NotifySettings, profiles: OwnerProfiles,
                     *, enabled: bool = True, hours: int = 24) -> SettingsSilencePlanner:
        """时长越界在造 ``SilenceSettings`` 时就抛 ``ValueError``。"""
        return planner_for(clock, settings, profiles,
                           SilenceSettings(enabled=enabled, hours=hours))


class _CountingDocs:
    """包一层文档存储，记下读写。"""

    def __init__(self, inner: object) -> None:
        """包住真的文档存储。"""
        self.inner = inner
        self.reads: list[str] = []
        self.writes: list[str] = []

    async def get(self, scope: Scope, collection: str, id: str) -> object:
        """记下读。"""
        self.reads.append(collection)
        return await self.inner.get(scope, collection, id)  # type: ignore[attr-defined]

    async def put(self, *args: object, **kw: object) -> object:
        """不该写。"""
        self.writes.append(str(args[1]))
        raise AssertionError("规划器不该写")


async def test_reads_only_settings_document() -> None:
    """能等的读一份设置文档、不写；不能等的什么都不读。"""
    storage = MemoryStorage(clock=lambda: NOW)
    request = wait_request()
    async with storage.unit_of_work(request.scope) as uow:
        await save_settings(uow.documents, request.scope, SilenceSettings(hours=4), version=None)
    docs = _CountingDocs(storage.documents)
    clock = FakeClock(NOW)
    profiles = FakeOwnerProfiles()
    notifier = RecordingNotifier(NOTIFY_SETTINGS, clock=clock, profiles=profiles)

    async def read(scope: Scope) -> SilenceSettings:
        """经包了一层的存储读。"""
        return await settings_or_default(docs, scope, 24)  # type: ignore[arg-type]

    planner = SettingsSilencePlanner(settings=read, notifier=lambda: notifier,
                                     profiles=lambda: profiles, limits=SilenceLimits())
    plan = await planner.plan(request, now=NOW)
    assert plan is not None and plan.wait_until == sh(8, 19)
    assert docs.reads == [SETTINGS] and docs.writes == []
    assert WATCHES not in docs.reads
    assert await planner.plan(wait_request(on_silence=None), now=NOW) is None
    assert docs.reads == [SETTINGS]


async def test_storage_errors_propagate() -> None:
    """读设置出错照常往外抛，不当成「不等」。"""
    async def broken(scope: Scope) -> SilenceSettings:
        """坏掉的存储。"""
        raise RuntimeError("库挂了")

    profiles = FakeOwnerProfiles()
    notifier = RecordingNotifier(NOTIFY_SETTINGS, clock=FakeClock(NOW), profiles=profiles)
    planner = SettingsSilencePlanner(settings=broken, notifier=lambda: notifier,
                                     profiles=lambda: profiles, limits=SilenceLimits())
    with pytest.raises(RuntimeError):
        await planner.plan(wait_request(), now=NOW)
