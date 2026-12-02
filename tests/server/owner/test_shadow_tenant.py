"""影子租户：建与按三步顺序删。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, cast

import pytest

from server.kernel.errors import ConflictError
from server.kernel.owner.shadow_tenant import create_shadow_tenant, erase_shadow_tenant
from server.kernel.scope import OwnerId

if TYPE_CHECKING:
    from server.kernel.owner.identity import IdentityStore, InMemoryIdentityStore
    from server.kernel.storage.controlplane import ControlPlaneStore, InMemoryControlPlane

OID = OwnerId("own_01JSHADOW000000000000000000")
NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)


class _RecordingControl:
    """只记调用顺序的控制面。"""

    def __init__(self, calls: list[str]) -> None:
        """共用一张调用记录。"""
        self.calls = calls

    async def erase_tenant_data(self, tenant_id: str) -> None:
        """记一笔。"""
        self.calls.append("erase_tenant_data")

    async def erase_tenant(self, tenant_id: str) -> None:
        """记一笔。"""
        self.calls.append("erase_tenant")


class _RecordingIdentity:
    """只记调用顺序的身份存储。"""

    def __init__(self, calls: list[str]) -> None:
        """共用一张调用记录。"""
        self.calls = calls

    async def erase_tenant(self, tenant_id: str) -> None:
        """记一笔。"""
        self.calls.append("identity.erase_tenant")


async def test_erase_order() -> None:
    """先删控制面数据，再删身份存储，最后删租户行。"""
    calls: list[str] = []
    await erase_shadow_tenant(cast("ControlPlaneStore", _RecordingControl(calls)),
                              cast("IdentityStore", _RecordingIdentity(calls)), OID)
    assert calls == ["erase_tenant_data", "identity.erase_tenant", "erase_tenant"]


async def test_create_then_erase(control: InMemoryControlPlane,
                                 identity: InMemoryIdentityStore) -> None:
    """真的内存控制面：建出 personal 租户，删后不在；重复建抛冲突。"""
    await create_shadow_tenant(control, OID, now=NOW)
    tenant = await control.get_tenant(OID)
    assert tenant is not None and tenant.name == "personal"
    assert tenant.created_at == NOW.timestamp()
    with pytest.raises(ConflictError):
        await create_shadow_tenant(control, OID, now=NOW)
    await erase_shadow_tenant(control, identity, OID)
    assert await control.get_tenant(OID) is None
