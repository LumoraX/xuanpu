"""授权的取法：插件不存令牌，每次调用向宿主要一份当下有效的授权。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from server.kernel.scope import Scope


@dataclass(frozen=True)
class Grant:
    """一份当下有效的授权。

    Attributes:
        connection_id: 连接 id（授权失效时据此让主人重新授权）。
        access_token: 访问令牌（只在这一次调用里用，不落库、不写日志）。
        owner_ids: 主人在对方那边的身份（邮箱、open_id 等），用来认出「参与人只有主人自己」。
        account: 对方那边的账号显示名。
    """

    connection_id: str
    access_token: str = field(repr=False)
    owner_ids: tuple[str, ...]
    account: str


class GrantSource(Protocol):
    """按作用域取授权；``refresh=True`` 表示刚才的令牌被拒了，要换新的。"""

    async def __call__(self, scope: Scope, *, refresh: bool = False) -> Grant:
        """返回这位主人在这一家的授权；没连抛 ``SourceNotConnected``。"""
        ...
