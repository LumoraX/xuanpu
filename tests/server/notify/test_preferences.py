"""通知设置：默认值、范围校验、改写发 SettingsChanged、按主人隔离、版本冲突重试。"""

from __future__ import annotations

from datetime import UTC, datetime, time
from typing import TYPE_CHECKING, Any

import pytest
from pydantic import ValidationError

from server.kernel.notify.ports import NotifySettings
from server.kernel.notify.preferences import NotifyPreferences, PreferenceStore
from server.kernel.scope import OWNER_LABEL
from server.kernel.storage.memory import MemoryStorage
from server.kernel.storage.ports import VersionConflict
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from server.kernel.scope import Scope

_NOW = datetime(2026, 12, 1, 2, tzinfo=UTC)


@pytest.fixture
def storage() -> MemoryStorage:
    """内存存储，时钟固定。"""
    return MemoryStorage(clock=lambda: _NOW)


async def _settings_events(storage: MemoryStorage, scope: Scope) -> list[dict[str, Any]]:
    """读这位主人的 SettingsChanged 载荷。"""
    envelopes = await storage.read(scope, types={"notify.SettingsChanged"})
    return [e.payload for e in envelopes]


async def test_defaults(storage: MemoryStorage) -> None:
    """没有设置文档时给默认值，且不落库。"""
    store = PreferenceStore(storage)
    prefs = await store.get(scope_for("own_a"))
    assert prefs == NotifyPreferences()
    assert prefs.email_enabled is True
    assert prefs.self_message_enabled is False
    assert prefs.to_settings() == NotifySettings(time(8), time(22), time(8), 3)
    assert await storage.documents.get(scope_for("own_a"), "notify.settings", "current") is None


@pytest.mark.parametrize("bad", [
    {"daily_limit": 21},
    {"daily_limit": -1},
    {"brief_time": "25:00"},
    {"quiet_start": "8:00"},
    {"quiet_end": "08:60"},
    {"unknown": True},
])
def test_rejects_out_of_range(bad: dict[str, Any]) -> None:
    """超出范围、格式不对、多余字段都抛 ValidationError。"""
    with pytest.raises(ValidationError):
        NotifyPreferences.model_validate(bad)


def test_frozen() -> None:
    """设置模型不可变。"""
    prefs = NotifyPreferences()
    with pytest.raises(ValidationError):
        prefs.daily_limit = 5


async def test_replace_emits_settings_changed(storage: MemoryStorage) -> None:
    """改成 07:30：返回旧的 08:00，文档落库，事件日志里一条 SettingsChanged。"""
    scope = scope_for("own_a")
    store = PreferenceStore(storage)
    new = NotifyPreferences(brief_time="07:30", daily_limit=5, email_enabled=False)
    old = await store.replace(scope, new)
    assert old.brief_time == "08:00"
    assert await store.get(scope) == new
    doc = await storage.documents.get(scope, "notify.settings", "current")
    assert doc is not None
    assert doc.label == OWNER_LABEL
    assert await _settings_events(storage, scope) == [{
        "brief_time": "07:30", "quiet_start": "22:00", "quiet_end": "08:00",
        "daily_limit": 5}]


async def test_replace_twice_updates_existing(storage: MemoryStorage) -> None:
    """第二次改写带期望版本覆盖已有文档，返回上一次的值，再发一条事件。"""
    scope = scope_for("own_a")
    store = PreferenceStore(storage)
    await store.replace(scope, NotifyPreferences(brief_time="07:30"))
    old = await store.replace(scope, NotifyPreferences(brief_time="09:00"))
    assert old.brief_time == "07:30"
    assert (await store.get(scope)).brief_time == "09:00"
    assert [e["brief_time"] for e in await _settings_events(storage, scope)] == [
        "07:30", "09:00"]


async def test_isolated_by_owner(storage: MemoryStorage) -> None:
    """A 改了，B 读到的仍是默认，B 的日志里没有事件。"""
    store = PreferenceStore(storage)
    await store.replace(scope_for("own_a"), NotifyPreferences(daily_limit=0))
    assert await store.get(scope_for("own_b")) == NotifyPreferences()
    assert await _settings_events(storage, scope_for("own_b")) == []


class _ConflictingStorage:
    """包一层存储：前 ``conflicts`` 次事务在退出时抛 VersionConflict（模拟并发改写）。"""

    def __init__(self, inner: MemoryStorage, conflicts: int) -> None:
        """记下内层存储与要制造的冲突次数。"""
        self._inner = inner
        self.documents = inner.documents
        self.blobs = inner.blobs
        self.index = inner.index
        self.remaining = conflicts
        self.attempts = 0

    def unit_of_work(self, scope: Scope) -> Any:
        """开一个可能冲突的事务。"""
        return _ConflictingUow(self, self._inner.unit_of_work(scope))


class _ConflictingUow:
    """把内层事务包起来，按需在提交前回滚并抛 VersionConflict。"""

    def __init__(self, owner: _ConflictingStorage, inner: Any) -> None:
        """记下外层计数与内层事务。"""
        self._owner = owner
        self._inner = inner

    async def __aenter__(self) -> Any:
        """开始内层事务。"""
        self._owner.attempts += 1
        return await self._inner.__aenter__()

    async def __aexit__(self, *exc: object) -> None:
        """还有冲突额度就回滚并抛冲突，否则照常提交。"""
        if exc[0] is None and self._owner.remaining > 0:
            self._owner.remaining -= 1
            await self._inner.__aexit__(VersionConflict, VersionConflict("并发"), None)
            raise VersionConflict("并发")
        await self._inner.__aexit__(*exc)


async def test_replace_retries_on_conflict(storage: MemoryStorage) -> None:
    """冲突几次后成功：只落一条事件。"""
    wrapped = _ConflictingStorage(storage, conflicts=2)
    store = PreferenceStore(wrapped)  # type: ignore[arg-type]
    scope = scope_for("own_a")
    await store.replace(scope, NotifyPreferences(brief_time="07:30"))
    assert wrapped.attempts == 3
    assert len(await _settings_events(storage, scope)) == 1


async def test_replace_gives_up_after_five(storage: MemoryStorage) -> None:
    """连续冲突 5 次就抛 VersionConflict，不悄悄丢掉主人的修改。"""
    wrapped = _ConflictingStorage(storage, conflicts=10)
    store = PreferenceStore(wrapped)  # type: ignore[arg-type]
    scope = scope_for("own_a")
    with pytest.raises(VersionConflict):
        await store.replace(scope, NotifyPreferences(brief_time="07:30"))
    assert wrapped.attempts == 5
    assert await _settings_events(storage, scope) == []
