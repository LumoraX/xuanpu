"""隔间的契约套件（W4-0 契约稿第 6.2、11 节）：假实现在 W4-0 跑，O3 的真实现继承同一个类再跑一遍。

用法：继承 ``CompartmentsContract``，实现钩子 ``make_compartments(clock, *, cleaners, organizations)``：
交回 ``CompartmentsHarness``——``api`` 满足 ``CompartmentsApi``，``access`` 满足 ``CompartmentAccess``
（可以是同一个对象）。``cleaners`` 要登记成退出时调的清理钩子；个人主人 ``own_a``、``own_b`` 与
``organizations`` 里的组织主人由钩子建好。时钟起点 ``2026-12-07T09:00Z``。

本模块不以 ``test_`` 开头、基类不以 ``Test`` 开头，pytest 不会单独收集它。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest

from server.kernel.errors import ConflictError, InvalidRequestError, NotFoundError
from server.kernel.federation.ports import BindingId
from server.kernel.scope import Compartment, OwnerId
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from server.contexts.governance.compartments_api import CompartmentCleaner, CompartmentsApi
    from server.kernel.scope import CompartmentAccess, Scope

T0 = datetime(2026, 12, 7, 9, tzinfo=UTC)
A = scope_for("own_a")
B = scope_for("own_b")
REALM = Compartment("realm", "rlm_1")


@dataclass(frozen=True)
class CompartmentsHarness:
    """被测的隔间实现。"""

    api: CompartmentsApi
    access: CompartmentAccess


class RecordingCleaner:
    """记下每次清理调用的清理钩子。"""

    def __init__(self, purged: int = 3) -> None:
        """``purged`` 是每次交回的条数。"""
        self.calls: list[tuple[str, Compartment]] = []
        self._purged = purged

    async def purge_org_cache(self, scope: Scope, compartment: Compartment) -> int:
        """记一笔。"""
        self.calls.append((str(scope.owner_id), compartment))
        return self._purged


class _Clock:
    """可拨的钟。"""

    def __init__(self) -> None:
        """从 ``T0`` 起。"""
        self.now = T0

    def __call__(self) -> datetime:
        """当前时间。"""
        return self.now


class CompartmentsContract:
    """``CompartmentsApi`` 与 ``CompartmentAccess`` 的契约。"""

    def make_compartments(self, clock: Callable[[], datetime], *,
                          cleaners: Sequence[CompartmentCleaner],
                          organizations: Sequence[str]) -> CompartmentsHarness:
        """造被测实现（见模块说明）。"""
        raise NotImplementedError

    def _setup(self) -> tuple[CompartmentsHarness, list[RecordingCleaner], _Clock]:
        """两个清理钩子、一家组织 ``own_o``。"""
        clock = _Clock()
        cleaners = [RecordingCleaner(), RecordingCleaner(purged=0)]
        harness = self.make_compartments(clock, cleaners=cleaners, organizations=["own_o"])
        return harness, cleaners, clock

    async def _open(self, api: CompartmentsApi, realm_id: str = "rlm_1",
                    name: str = "某组织") -> None:
        """甲开一个组织隔间。"""
        await api.open_compartment(A, realm_id=realm_id, display_name=name, kind="organization",
                                   binding_id=BindingId("bnd_1"), org_owner_id=OwnerId("own_o"))

    async def test_open_and_list(self) -> None:
        """开两个隔间按先后列出；同号再开冲突；组织主人不能开；空名是请求错误。"""
        h, _, clock = self._setup()
        await self._open(h.api)
        clock.now = T0 + timedelta(minutes=1)
        await h.api.open_compartment(A, realm_id="rlm_2", display_name="某企业",
                                     kind="enterprise_account")
        records = await h.api.list_compartments(A)
        assert [(r.compartment, r.state, r.opened_at) for r in records] == [
            (REALM, "active", T0), (Compartment("realm", "rlm_2"), "active", clock.now)]
        assert (records[0].binding_id, records[0].org_owner_id, records[0].kind) == (
            "bnd_1", "own_o", "organization")
        assert (records[1].binding_id, records[1].org_owner_id) == (None, None)
        with pytest.raises(ConflictError):
            await self._open(h.api)
        with pytest.raises(InvalidRequestError):
            await h.api.open_compartment(scope_for("own_o"), realm_id="rlm_9", display_name="x",
                                         kind="organization")
        with pytest.raises(InvalidRequestError):
            await self._open(h.api, realm_id="rlm_3", name=" ")
        assert await h.access.can_enter(OwnerId("own_a"), REALM, write=True) is True

    async def test_exit_purges_and_closes(self) -> None:
        """退出时调全部清理钩子；之后不在列表里、不算开着、写不进去；私人隔间不受影响。"""
        h, cleaners, clock = self._setup()
        await self._open(h.api)
        clock.now = T0 + timedelta(hours=1)
        record = await h.api.exit_compartment(A, "rlm_1")
        assert (record.state, record.exited_at, record.cache_purged_at) == (
            "exited", clock.now, clock.now)
        assert [c.calls for c in cleaners] == [[("own_a", REALM)], [("own_a", REALM)]]
        assert await h.api.list_compartments(A) == []
        assert [r.state for r in await h.api.list_compartments(A, include_exited=True)] == [
            "exited"]
        assert await h.api.is_active_compartment(OwnerId("own_a"), REALM) is False
        assert await h.access.can_enter(OwnerId("own_a"), REALM, write=True) is False
        assert await h.access.can_enter(OwnerId("own_a"), Compartment.private(), write=True)
        assert await h.api.is_active_compartment(OwnerId("own_a"), Compartment.private())
        with pytest.raises(ConflictError):
            await h.api.exit_compartment(A, "rlm_1")
        with pytest.raises(NotFoundError):
            await h.api.exit_compartment(A, "rlm_nope")

    async def test_exit_without_purge(self) -> None:
        """``purge_cache=False``：不调钩子、不记清理时间，隔间照样关。"""
        h, cleaners, _ = self._setup()
        await self._open(h.api)
        record = await h.api.exit_compartment(A, "rlm_1", purge_cache=False)
        assert (record.state, record.cache_purged_at) == ("exited", None)
        assert all(c.calls == [] for c in cleaners)
        assert await h.access.can_enter(OwnerId("own_a"), REALM, write=True) is False

    async def test_owners_are_isolated(self) -> None:
        """乙看不到甲的隔间，也进不去；乙可以开同号的隔间，与甲互不影响。"""
        h, _, _ = self._setup()
        await self._open(h.api)
        assert await h.api.list_compartments(B, include_exited=True) == []
        assert await h.api.is_active_compartment(OwnerId("own_b"), REALM) is False
        assert await h.access.can_enter(OwnerId("own_b"), REALM, write=False) is False
        with pytest.raises(NotFoundError):
            await h.api.exit_compartment(B, "rlm_1")
        await h.api.open_compartment(B, realm_id="rlm_1", display_name="另一家",
                                     kind="organization")
        await h.api.exit_compartment(B, "rlm_1")
        assert await h.api.is_active_compartment(OwnerId("own_a"), REALM) is True
