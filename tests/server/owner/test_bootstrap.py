"""本机开通与找回：设置链接、找回链接、邀请链接。"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from server.kernel.errors import InvalidRequestError, NotFoundError
from server.kernel.owner.bootstrap import OwnerBootstrapService
from tests.server.owner.conftest import PUBLIC_URL, link_token

if TYPE_CHECKING:
    from server.kernel.owner.directory_memory import MemoryOwnerDirectory
    from server.kernel.owner.ports import OwnerBootstrap
    from tests.fakes.notify import FakeTransactionalMail
    from tests.server.owner.conftest import AccountsFactory

EMAIL = "me@example.com"
PW = "correct horse battery"
IP = "10.0.0.1"


def _token(link: str) -> str:
    """取链接片段里的令牌。"""
    return link.split("#token=", 1)[1]


async def test_setup_link_creates_first_owner(accounts: AccountsFactory,
                                              directory: MemoryOwnerDirectory) -> None:
    """没有主人时给设置链接；用它建出第一位主人后不再给。"""
    acc = accounts("closed")
    boot = OwnerBootstrapService(acc, directory)
    _port: OwnerBootstrap = boot
    link = await boot.setup_link()
    assert link is not None and link.startswith(f"{PUBLIC_URL}/setup#token=")
    done = await acc.signup(email=EMAIL, password=PW, setup_token=_token(link), client_ip=IP)
    assert done is not None and done.created
    assert await boot.setup_link() is None


async def test_reset_link(accounts: AccountsFactory, directory: MemoryOwnerDirectory,
                          mail: FakeTransactionalMail) -> None:
    """认识的邮箱给一条能用的找回链接；不认识的 404。"""
    acc = accounts()
    await acc.signup(email=EMAIL, password=PW, client_ip=IP)
    await acc.verify_email(link_token(mail))
    boot = OwnerBootstrapService(acc, directory)
    link = await boot.reset_link(" Me@Example.com")
    assert link.startswith(f"{PUBLIC_URL}/reset-password#token=")
    await acc.reset_password(_token(link), "a brand new secret")
    assert (await acc.login(EMAIL, "a brand new secret")).owner_id
    with pytest.raises(NotFoundError):
        await boot.reset_link("nobody@example.com")


async def test_invite_link_single_use(accounts: AccountsFactory,
                                      directory: MemoryOwnerDirectory) -> None:
    """``invite`` 策略下邀请链接能用一次。"""
    acc = accounts("invite")
    boot = OwnerBootstrapService(acc, directory)
    link = await boot.invite_link()
    assert link.startswith(f"{PUBLIC_URL}/signup#token=")
    done = await acc.signup(email=EMAIL, password=PW, setup_token=_token(link), client_ip=IP)
    assert done is not None
    with pytest.raises(InvalidRequestError):
        await acc.signup(email="you@example.com", password=PW, setup_token=_token(link),
                         client_ip=IP)
