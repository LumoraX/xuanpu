"""W4-0a：签发器的隔间与组织管理员签发（契约稿第 3.2 节），假实现与目录真实现各跑一遍；
连同 ``OrgAdminVerifier``、``CompartmentAccess`` 两个假实现的行为。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest

from server.kernel.owner.directory_memory import MemoryOwnerDirectory
from server.kernel.owner.domain import Owner
from server.kernel.owner.scope_issuer import DirectoryScopeIssuer
from server.kernel.scope import Compartment, ManagedOrgSummary, NotOrgAdminError, OwnerId
from tests.contracts.owner_suite import ScopeIssuerV3Contract
from tests.fakes.scope import FakeCompartmentAccess, FakeOrgAdminVerifier, FakeScopeIssuer

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from server.kernel.scope import CompartmentAccess, OrgAdminVerifier, ScopeIssuer

T0 = datetime(2026, 12, 7, 9, tzinfo=UTC)


def _verifier(admins: Mapping[str, Sequence[str]]) -> FakeOrgAdminVerifier:
    """按「个人 → 组织」表登记管理员。"""
    verifier = FakeOrgAdminVerifier()
    for person, orgs in admins.items():
        for org in orgs:
            verifier.grant(person, org)
    return verifier


class TestFakeIssuerV3(ScopeIssuerV3Contract):
    """假签发器。"""

    async def make_v3_issuer(self, *, persons: Sequence[str], organizations: Sequence[str],
                             inactive: Sequence[str],
                             admins: Mapping[str, Sequence[str]]) -> ScopeIssuer:
        """假签发器只认不活跃与组织两个集合，管理员经假核验。"""
        return FakeScopeIssuer(inactive=set(inactive), organizations=set(organizations),
                               org_admins=_verifier(admins))


class TestDirectoryIssuerV3(ScopeIssuerV3Contract):
    """目录签发器（内存目录）。"""

    async def make_v3_issuer(self, *, persons: Sequence[str], organizations: Sequence[str],
                             inactive: Sequence[str],
                             admins: Mapping[str, Sequence[str]]) -> ScopeIssuer:
        """内存目录里建好个人、组织与注销中的主人，注入假核验。"""
        d = MemoryOwnerDirectory()
        for o in persons:
            await d.create_owner(Owner(OwnerId(o), "active", None), None)
        for o in organizations:
            await d.create_organization(OwnerId(o), now=T0)
        for o in inactive:
            await d.create_owner(Owner(OwnerId(o), "erasing", None), None)
        return DirectoryScopeIssuer(d, org_admins=_verifier(admins))


async def test_directory_issuer_without_verifier_refuses_everyone() -> None:
    """没注入核验端口（O2 还没接上）：谁都切不到组织，失败即拒。"""
    d = MemoryOwnerDirectory()
    await d.create_owner(Owner(OwnerId("own_a"), "active", None), None)
    await d.create_organization(OwnerId("own_o"), now=T0)
    issuer = DirectoryScopeIssuer(d)
    with pytest.raises(NotOrgAdminError, match="还没有接上"):
        await issuer.org_admin(OwnerId("own_a"), OwnerId("own_o"))


async def test_fake_org_admin_verifier() -> None:
    """登记后核验为真、列出管理的组织；撤掉后为假、列表为空。"""
    fake = FakeOrgAdminVerifier()
    verifier: OrgAdminVerifier = fake
    fake.grant("own_a", "own_o", display_name="甲组织", binding_id="bnd_1")
    assert await verifier.verify_admin(OwnerId("own_a"), OwnerId("own_o")) is True
    assert await verifier.verify_admin(OwnerId("own_b"), OwnerId("own_o")) is False
    assert await verifier.list_managed(OwnerId("own_a")) == (
        ManagedOrgSummary(OwnerId("own_o"), "甲组织", "bnd_1"),)
    fake.revoke("own_a", "own_o")
    assert await verifier.verify_admin(OwnerId("own_a"), OwnerId("own_o")) is False
    assert await verifier.list_managed(OwnerId("own_a")) == ()


async def test_fake_compartment_access() -> None:
    """私人隔间总能进；开着的组织隔间能读写；退出后写为假，读按 ``readable``；别人的隔间进不去。"""
    fake = FakeCompartmentAccess()
    access: CompartmentAccess = fake
    realm = Compartment("realm", "org_1")
    a = OwnerId("own_a")
    assert await access.can_enter(a, Compartment.private(), write=True) is True
    assert await access.can_enter(a, realm, write=False) is False
    fake.open("own_a", realm)
    assert await access.can_enter(a, realm, write=True) is True
    assert await access.can_enter(OwnerId("own_b"), realm, write=False) is False
    fake.close("own_a", realm)
    assert await access.can_enter(a, realm, write=True) is False
    assert await access.can_enter(a, realm, write=False) is False
    fake.open("own_a", realm)
    fake.close("own_a", realm, readable=True)
    assert await access.can_enter(a, realm, write=True) is False
    assert await access.can_enter(a, realm, write=False) is True
