"""``validate_tenant_id`` 放宽：旧形状照旧，另接受主人 id。"""

from __future__ import annotations

import pytest

from server.kernel.owner.tenancy import validate_tenant_id
from server.kernel.scope import new_owner_id


def test_validate_tenant_id_accepts_owner_ids() -> None:
    """主人 id 通过；大小写不对、含 I 的 ULID 仍拒；旧形状照旧。"""
    oid = new_owner_id()
    assert validate_tenant_id(oid) == oid
    assert validate_tenant_id("acme-corp") == "acme-corp"
    for bad in ("own_lower", "own_" + "I" * 26, "own_" + "A" * 25, "Own_" + "A" * 26):
        with pytest.raises(ValueError):
            validate_tenant_id(bad)
