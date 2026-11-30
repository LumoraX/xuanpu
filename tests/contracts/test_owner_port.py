"""主人端口与密钥库假实现的契约测试（规范第 7.6 节、第 10 节）。"""

from __future__ import annotations

from zoneinfo import ZoneInfoNotFoundError

import pytest

from server.kernel.errors import InvalidRequestError, NotFoundError, SecretMissingError
from server.kernel.secrets import SecretVault
from tests.fakes.owner import FakeOwnerBootstrap, FakeOwnerProfiles
from tests.fakes.scope import scope_for
from tests.fakes.secrets import MemorySecretVault

A = scope_for("own_a")
B = scope_for("own_b")


async def test_owner_profiles_fake_defaults() -> None:
    """默认上海时区、简体中文；资料里的主人 id 就是作用域的主人。"""
    profiles = FakeOwnerProfiles()
    profile = await profiles.profile(A)
    assert (profile.owner_id, profile.timezone, profile.locale) == ("own_a", "Asia/Shanghai",
                                                                   "zh-CN")
    assert profile.email is None


async def test_owner_profiles_override_per_owner() -> None:
    """改一位主人的资料不影响别人；不认得的时区与字段当场报错。"""
    profiles = FakeOwnerProfiles(timezone="Europe/Berlin", locale="en")
    profiles.set("own_b", timezone="America/New_York", email="b@example.com")
    assert (await profiles.profile(A)).timezone == "Europe/Berlin"
    other = await profiles.profile(B)
    assert (other.timezone, other.email, other.locale) == ("America/New_York", "b@example.com",
                                                           "en")
    with pytest.raises(ZoneInfoNotFoundError):
        profiles.set("own_b", timezone="Mars/Olympus")
    with pytest.raises(ValueError, match="没有字段"):
        profiles.set("own_b", nickname="x")
    with pytest.raises(ZoneInfoNotFoundError):
        FakeOwnerProfiles(timezone="Nowhere/Land")


async def test_owner_bootstrap_setup_and_reset() -> None:
    """还没主人时给开通链接，有了就不给；找回只认已开通的邮箱。"""
    boot = FakeOwnerBootstrap()
    link = await boot.setup_link()
    assert link is not None and "/setup?token=" in link
    boot.emails.add("me@example.com")
    assert await boot.setup_link() is None
    assert "/reset?token=" in await boot.reset_link("me@example.com")
    with pytest.raises(NotFoundError):
        await boot.reset_link("who@example.com")


async def test_memory_secret_vault_isolated_by_tenant() -> None:
    """按租户隔离；缺了抛 ``SecretMissingError``；名字与取值照真库校验。"""
    vault = MemorySecretVault()
    assert isinstance(vault, SecretVault)
    await vault.put("t1", "model-key", "sk-1", actor="owner")
    await vault.put("t2", "model-key", "sk-2", actor="owner")
    assert await vault.get("t1", "model-key") == "sk-1"
    assert await vault.names("t1") == ["model-key"]
    assert await vault.delete("t1", "model-key") is True
    assert await vault.delete("t1", "model-key") is False
    with pytest.raises(SecretMissingError):
        await vault.get("t1", "model-key")
    assert await vault.get("t2", "model-key") == "sk-2"
    with pytest.raises(InvalidRequestError):
        await vault.put("t1", "Bad Name", "v", actor="owner")
    with pytest.raises(InvalidRequestError):
        await vault.put("t1", "empty", "", actor="owner")
