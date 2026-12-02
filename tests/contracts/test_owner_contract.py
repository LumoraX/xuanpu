"""主人端口契约：假实现与真实现都过同一套用例。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from server.kernel.owner.directory_memory import MemoryOwnerDirectory
from server.kernel.owner.domain import Owner
from server.kernel.owner.ports import OwnerProfile
from server.kernel.owner.profiles import DocumentOwnerProfiles, Preferences, ProfileStore
from server.kernel.owner.scope_issuer import DirectoryScopeIssuer
from server.kernel.scope import OwnerId
from server.kernel.storage.memory import MemoryStorage
from tests.contracts.owner_suite import OwnerProfilesContract, ScopeIssuerContract
from tests.fakes.owner import FakeOwnerProfiles
from tests.fakes.scope import FakeScopeIssuer, scope_for

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from server.kernel.owner.ports import OwnerProfiles
    from server.kernel.scope import ScopeIssuer


class TestFakeIssuer(ScopeIssuerContract):
    """假签发器。"""

    async def make_issuer(self, *, active: Sequence[str], inactive: Sequence[str]) -> ScopeIssuer:
        """假签发器只认 inactive 集合。"""
        return FakeScopeIssuer(inactive=set(inactive))


class TestDirectoryIssuer(ScopeIssuerContract):
    """目录签发器。"""

    async def make_issuer(self, *, active: Sequence[str], inactive: Sequence[str]) -> ScopeIssuer:
        """内存目录里建好 active 与 erasing 的主人。"""
        d = MemoryOwnerDirectory()
        for o in active:
            await d.create_owner(Owner(OwnerId(o), "active", None), None)
        for o in inactive:
            await d.create_owner(Owner(OwnerId(o), "erasing", None), None)
        return DirectoryScopeIssuer(d)


class TestFakeProfiles(OwnerProfilesContract):
    """假资料端口。"""

    async def make_profiles(self, owners: Mapping[str, dict[str, Any]]) -> OwnerProfiles:
        """逐位主人 ``set``。"""
        fake = FakeOwnerProfiles()
        for owner_id, fields in owners.items():
            fake.set(owner_id, **fields)
        return fake


class TestDocumentProfiles(OwnerProfilesContract):
    """文档资料端口。"""

    async def make_profiles(self, owners: Mapping[str, dict[str, Any]]) -> OwnerProfiles:
        """逐位主人在内存存储里建资料文档。"""
        storage = MemoryStorage()
        store = ProfileStore(storage)
        for owner_id, fields in owners.items():
            scope = scope_for(owner_id)
            profile = OwnerProfile(
                owner_id=OwnerId(owner_id), display_name=fields.get("display_name", "主人"),
                email=fields.get("email"), locale=fields["locale"], timezone=fields["timezone"])
            async with storage.unit_of_work(scope) as uow:
                await store.create(uow, scope, profile, Preferences())
        return DocumentOwnerProfiles(storage)
