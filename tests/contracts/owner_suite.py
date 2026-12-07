"""主人端口的契约用例：签发器与资料读取，假实现与真实现共用。

子类实现钩子 ``make_issuer`` / ``make_profiles``；本类名不以 ``Test`` 开头，pytest 不会单独收集。
用例抽自 ``test_scope.py`` 与 ``test_owner_port.py``。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from server.kernel.errors import InvalidRequestError
from server.kernel.scope import Actor, Compartment, NotOrgAdminError, OwnerId, OwnerInactive, Scope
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


class ScopeIssuerV3Contract:
    """``ScopeIssuer`` 的第三版契约（W4-0 契约稿第 3.2 节）：隔间签发与组织管理员签发。

    第一版的 ``ScopeIssuerContract`` 不加用例；签发器的真实现与假实现另外继承本类。
    """

    async def make_v3_issuer(self, *, persons: Sequence[str], organizations: Sequence[str],
                             inactive: Sequence[str],
                             admins: Mapping[str, Sequence[str]]) -> ScopeIssuer:
        """造签发器：``persons`` 是活跃的个人主人，``organizations`` 是活跃的组织主人，
        ``inactive`` 是不活跃的个人主人，``admins`` 是个人主人 → 其管理的组织。"""
        raise NotImplementedError

    async def _issuer(self) -> ScopeIssuer:
        """标准布置：个人 a、b，组织 o（a 管）、p（没人管），不活跃个人 x。"""
        return await self.make_v3_issuer(persons=["own_a", "own_b"], organizations=["own_o", "own_p"],
                                         inactive=["own_x"], admins={"own_a": ["own_o"]})

    async def test_default_compartment_unchanged(self) -> None:
        """不传隔间时 ``owner`` 与 ``system`` 与第一版逐字相同（私人隔间）。"""
        issuer = await self._issuer()
        assert await issuer.owner(OwnerId("own_a")) == Scope(
            OwnerId("own_a"), Compartment.private(), Actor("owner", "own_a"))
        assert await issuer.system(OwnerId("own_a"), actor_id="dispatcher") == Scope(
            OwnerId("own_a"), Compartment.private(), Actor("system", "dispatcher"))

    async def test_realm_compartment_for_person(self) -> None:
        """个人主人传组织隔间：签发对应隔间的作用域，主人与执行者不变。"""
        issuer = await self._issuer()
        realm = Compartment("realm", "org_1")
        s = await issuer.owner(OwnerId("own_a"), compartment=realm)
        assert (s.owner_id, s.compartment, s.actor) == ("own_a", realm, Actor("owner", "own_a"))
        sys_scope = await issuer.system(OwnerId("own_a"), actor_id="worker", compartment=realm)
        assert (sys_scope.compartment, sys_scope.actor) == (realm, Actor("system", "worker"))

    async def test_realm_compartment_refused_for_organization(self) -> None:
        """组织玄圃只有私人隔间：传组织隔间是请求错误；私人隔间照常签发。"""
        issuer = await self._issuer()
        with pytest.raises(InvalidRequestError):
            await issuer.owner(OwnerId("own_o"), compartment=Compartment("realm", "org_1"))
        assert (await issuer.owner(OwnerId("own_o"))).compartment == Compartment.private()

    async def test_realm_compartment_refused_for_inactive(self) -> None:
        """不活跃的主人带隔间也签不出。"""
        issuer = await self._issuer()
        with pytest.raises(OwnerInactive):
            await issuer.owner(OwnerId("own_x"), compartment=Compartment("realm", "org_1"))

    async def test_org_admin_issues_admin_scope(self) -> None:
        """管理员切到组织：组织的私人隔间，执行者是 ``Actor("owner", 管理员)``。"""
        issuer = await self._issuer()
        s = await issuer.org_admin(OwnerId("own_a"), OwnerId("own_o"))
        assert s == Scope(OwnerId("own_o"), Compartment.private(), Actor("owner", "own_a"))

    async def test_org_admin_refuses_non_admin(self) -> None:
        """不是管理员（b 对 o、a 对没人管的 p）抛 ``not_org_admin``（403）。"""
        issuer = await self._issuer()
        for person, org in (("own_b", "own_o"), ("own_a", "own_p")):
            with pytest.raises(NotOrgAdminError) as caught:
                await issuer.org_admin(OwnerId(person), OwnerId(org))
            assert (caught.value.code, caught.value.status) == ("not_org_admin", 403)

    async def test_org_admin_refuses_person_target(self) -> None:
        """目标是个人主人、或签发人是组织：都抛 ``not_org_admin``。"""
        issuer = await self._issuer()
        with pytest.raises(NotOrgAdminError):
            await issuer.org_admin(OwnerId("own_a"), OwnerId("own_b"))
        with pytest.raises(NotOrgAdminError):
            await issuer.org_admin(OwnerId("own_o"), OwnerId("own_p"))

    async def test_org_admin_refuses_inactive(self) -> None:
        """签发人不活跃抛 ``OwnerInactive``。"""
        issuer = await self._issuer()
        with pytest.raises(OwnerInactive):
            await issuer.org_admin(OwnerId("own_x"), OwnerId("own_o"))
