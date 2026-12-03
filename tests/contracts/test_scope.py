"""作用域、标签与签发协议的契约测试。"""

from __future__ import annotations

import dataclasses
import re

import pytest

from server.kernel.errors import PlatformError
from server.kernel.scope import (
    EXTERNAL_LABEL,
    OWNER_LABEL,
    Actor,
    Compartment,
    OwnerInactive,
    new_owner_id,
)
from tests.fakes.scope import FakeScopeIssuer, scope_for, system_scope


def test_scope_is_frozen_and_hashable() -> None:
    """Scope 不可变且可哈希。"""
    s = scope_for("own_a")
    with pytest.raises(dataclasses.FrozenInstanceError):
        s.owner_id = "own_b"  # type: ignore[misc]
    assert hash(s) == hash(scope_for("own_a"))


def test_realm_compartment_requires_id() -> None:
    """realm 隔间必须带 realm_id，private 不得带。"""
    with pytest.raises(ValueError):
        Compartment(kind="realm")
    with pytest.raises(ValueError):
        Compartment(kind="private", realm_id="r1")
    assert Compartment(kind="realm", realm_id="r1").realm_id == "r1"


def test_butler_actor_id_is_fixed() -> None:
    """管家的 id 固定为 butler。"""
    with pytest.raises(ValueError):
        Actor("butler", "other")
    assert Actor("butler", "butler").id == "butler"


def test_as_actor_keeps_owner_and_compartment() -> None:
    """换执行者不换主人与隔间。"""
    s = scope_for("own_a").as_actor(Actor("artisan", "doc"))
    assert (s.owner_id, s.compartment, s.actor.kind) == ("own_a", Compartment.private(), "artisan")


def test_as_actor_cannot_promote_to_owner() -> None:
    """换执行者不能换成主人本人（含同一主人自己）：主人作用域只经签发器。"""
    butler = scope_for("own_a", Actor("butler", "butler"))
    for actor in (Actor("owner", "own_a"), Actor("owner", "own_b")):
        with pytest.raises(ValueError, match="主人"):
            butler.as_actor(actor)


def test_new_owner_id_shape() -> None:
    """主人 id 形如 own_ 加 ULID。"""
    assert re.fullmatch(r"own_[0-9A-HJKMNP-TV-Z]{26}", new_owner_id())


def test_default_labels() -> None:
    """默认标签常量。"""
    assert OWNER_LABEL.trust == "owner"
    assert EXTERNAL_LABEL.trust == "external"
    assert OWNER_LABEL.compartment == Compartment.private()
    assert OWNER_LABEL.sensitivity == "normal"


def test_scope_helpers() -> None:
    """测试夹具的默认执行者是主人本人；system_scope 是系统执行者。"""
    assert scope_for("own_a").actor == Actor("owner", "own_a")
    assert system_scope("own_a", "dispatcher").actor == Actor("system", "dispatcher")


def test_owner_inactive_is_platform_error() -> None:
    """OwnerInactive 是平台异常。"""
    assert issubclass(OwnerInactive, PlatformError)


async def test_issuer_system_scope_and_inactive_owner() -> None:
    """签发系统作用域；主人不活跃时两种签发都拒绝。"""
    issuer = FakeScopeIssuer(inactive={"own_x"})
    s = await issuer.system("own_a", actor_id="dispatcher")
    assert (s.actor.kind, s.actor.id) == ("system", "dispatcher")
    owner = await issuer.owner("own_a")
    assert owner.actor == Actor("owner", "own_a")
    with pytest.raises(OwnerInactive):
        await issuer.owner("own_x")
    with pytest.raises(OwnerInactive):
        await issuer.system("own_x", actor_id="dispatcher")
