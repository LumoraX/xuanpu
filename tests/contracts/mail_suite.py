"""``TransactionalMail`` 的契约（规范第 7.3 节）：假实现与 L11 的真实现都过同一套。

用法：继承 ``TransactionalMailContract``，实现 ``make_mail()``，交回（事务邮件，取「发出的
(收件人, 主题, 正文)」的函数）。本模块不以 ``test_`` 开头，pytest 不会单独收集它。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    from server.kernel.notify.ports import TransactionalMail

type Sent = list[tuple[str, str, str]]


class TransactionalMailContract:
    """``TransactionalMail`` 的契约用例。"""

    def make_mail(self) -> tuple[TransactionalMail, Callable[[], Sent]]:
        """造一个事务邮件，以及取发出记录的函数。"""
        raise NotImplementedError

    @pytest.fixture(autouse=True)
    def _env(self) -> None:
        """每条用例一个新的。"""
        self.mail, self.sent = self.make_mail()

    async def test_sends_one_mail(self) -> None:
        """发一封：收件人、主题、正文原样。"""
        await self.mail.send("new@example.com", "验证邮箱", "点链接", purpose="verify_email")
        assert self.sent() == [("new@example.com", "验证邮箱", "点链接")]

    async def test_rejects_non_address(self) -> None:
        """收件人不像邮箱抛 ``ValueError``，什么都没发。"""
        with pytest.raises(ValueError, match="邮箱"):
            await self.mail.send("not-an-address", "x", "y", purpose="invite")
        assert self.sent() == []

    async def test_all_purposes_accepted(self) -> None:
        """三种用途都能发。"""
        for purpose in ("verify_email", "reset_password", "invite"):
            await self.mail.send("a@example.com", purpose, "正文", purpose=purpose)  # type: ignore[arg-type]
        assert [s[1] for s in self.sent()] == ["verify_email", "reset_password", "invite"]
