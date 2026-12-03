"""主人端口的契约用例：签发器与资料读取，假实现与真实现共用。

子类实现钩子 ``make_issuer`` / ``make_profiles``；本类名不以 ``Test`` 开头，pytest 不会单独收集。
用例抽自 ``test_scope.py`` 与 ``test_owner_port.py``。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from server.kernel.scope import Actor, OwnerId, OwnerInactive
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from server.kernel.owner.ports import OwnerProfiles
    from server.kernel.scope import ScopeIssuer


class ScopeIssuerContract:
    """``ScopeIssuer`` 的契约。"""

    async def make_issuer(self, *, active: Sequence[str], inactive: Sequence[str]) -> ScopeIssuer:
        """造签发器：``active`` 里的主人可签发，``inactive`` 里的不行。"""
        raise NotImplementedError

    async def test_issues_owner_scope(self) -> None:
        """签发主人本人：私人隔间，执行者是主人本人。"""
        issuer = await self.make_issuer(active=["own_a"], inactive=["own_x"])
        s = await issuer.owner(OwnerId("own_a"))
        assert (s.owner_id, s.actor) == ("own_a", Actor("owner", "own_a"))
        assert s.compartment.kind == "private"

    async def test_issues_system_scope(self) -> None:
        """签发系统：执行者是 system 加给定 id。"""
        issuer = await self.make_issuer(active=["own_a"], inactive=["own_x"])
        s = await issuer.system(OwnerId("own_a"), actor_id="dispatcher")
        assert (s.actor.kind, s.actor.id) == ("system", "dispatcher")

    async def test_inactive_owner_refused_both_ways(self) -> None:
        """主人不活跃时两种签发都抛 ``OwnerInactive``。"""
        issuer = await self.make_issuer(active=["own_a"], inactive=["own_x"])
        with pytest.raises(OwnerInactive):
            await issuer.owner(OwnerId("own_x"))
        with pytest.raises(OwnerInactive):
            await issuer.system(OwnerId("own_x"), actor_id="dispatcher")


class OwnerProfilesContract:
    """``OwnerProfiles`` 的契约。"""

    async def make_profiles(self, owners: Mapping[str, dict[str, object]]) -> OwnerProfiles:
        """造资料端口：``owners`` 是各主人的 ``OwnerProfile`` 字段（不含 ``owner_id``）。"""
        raise NotImplementedError

    async def test_profile_owner_id_is_scope_owner(self) -> None:
        """资料里的主人 id 等于作用域的主人。"""
        profiles = await self.make_profiles({"own_a": {"timezone": "Asia/Shanghai", "locale": "zh-CN"}})
        assert (await profiles.profile(scope_for("own_a"))).owner_id == "own_a"

    async def test_given_timezone_and_locale_read_back(self) -> None:
        """给定的时区与语言读回一致。"""
        profiles = await self.make_profiles(
            {"own_a": {"timezone": "Europe/Berlin", "locale": "en", "email": "a@example.com"}})
        p = await profiles.profile(scope_for("own_a"))
        assert (p.timezone, p.locale, p.email) == ("Europe/Berlin", "en", "a@example.com")

    async def test_two_owners_independent(self) -> None:
        """两位主人互不影响。"""
        profiles = await self.make_profiles({
            "own_a": {"timezone": "Europe/Berlin", "locale": "en"},
            "own_b": {"timezone": "America/New_York", "locale": "zh-CN"},
        })
        a = await profiles.profile(scope_for("own_a"))
        b = await profiles.profile(scope_for("own_b"))
        assert (a.timezone, a.locale) == ("Europe/Berlin", "en")
        assert (b.timezone, b.locale) == ("America/New_York", "zh-CN")
