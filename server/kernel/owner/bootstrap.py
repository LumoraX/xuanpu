"""本机开通与找回：``OwnerBootstrap`` 的真实现。

只在本机进程里调用（L2 的 ``xuanpu up`` 打出首位主人的设置链接、本机找回口令的链接；运维打邀请
链接），不开 HTTP。链接里的令牌放在片段（``#token=``）里。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from server.composition._parts import Lazy
from server.kernel.errors import NotFoundError
from server.kernel.owner.domain import INVITE_TTL, SETUP_TTL, normalize_email

if TYPE_CHECKING:
    from server.kernel.owner.accounts import OwnerAccounts
    from server.kernel.owner.directory import OwnerDirectory


class OwnerBootstrapService:
    """设置链接、找回链接与邀请链接。"""

    def __init__(self, accounts: OwnerAccounts,
                 directory: Lazy[OwnerDirectory] | OwnerDirectory) -> None:
        """账号服务签令牌；目录查有没有主人、找登录方式。"""
        self._accounts = accounts
        self._directory = directory

    def _dir(self) -> OwnerDirectory:
        """取目录：``Lazy`` 就现取。"""
        d = self._directory
        return d.get() if isinstance(d, Lazy) else d

    async def setup_link(self) -> str | None:
        """首位主人的设置链接（24 小时）；已有主人时回 None。"""
        if await self._dir().has_owner():
            return None
        token = await self._accounts.issue_token("setup", ttl=SETUP_TTL)
        return self._accounts.link("setup", token)

    async def reset_link(self, email: str) -> str:
        """这个邮箱的找回链接（1 小时；同一主人旧的找回链接作废）。

        Raises:
            InvalidRequestError: 邮箱格式不对。
            NotFoundError: 没有这个邮箱的口令登录方式。
        """
        m = await self._dir().find_login("password", normalize_email(email))
        if m is None:
            raise NotFoundError("没有用这个邮箱注册的口令登录")
        return self._accounts.link("reset-password", await self._accounts.reset_token(m))

    async def invite_link(self, email: str | None = None) -> str:
        """邀请链接（7 天，用一次）；给了邮箱就只有这个邮箱能用。"""
        token = await self._accounts.issue_token("invite", email=email, ttl=INVITE_TTL)
        return self._accounts.link("signup", token)


__all__ = ["OwnerBootstrapService"]
