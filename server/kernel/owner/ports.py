"""主人的端口（规范第 7.6 节，真实现归 L1）。

时区、语言一律从 ``OwnerProfiles`` 读，各线不另存。``OwnerBootstrap`` 只在本机进程里用
（``xuanpu up``），不开 HTTP。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from server.kernel.owner.domain import OwnerKind  # noqa: TC001 —— get_type_hints 运行时解析
from server.kernel.scope import OwnerId  # noqa: TC001 —— get_type_hints 运行时解析

if TYPE_CHECKING:
    from server.kernel.scope import Scope


@dataclass(frozen=True)
class OwnerProfile:
    """主人的资料。

    Attributes:
        owner_id: 主人 id。
        display_name: 怎么称呼。
        email: 邮箱；可以没有。
        locale: 语言，如 ``zh-CN``、``en``。
        timezone: IANA 时区名，如 ``Asia/Shanghai``。
        kind: 主人类型，个人或组织；默认个人（第一版的构造方式不变）。
    """

    owner_id: OwnerId
    display_name: str
    email: str | None
    locale: str
    timezone: str
    kind: OwnerKind = "person"


class OwnerProfiles(Protocol):
    """读主人资料。"""

    async def profile(self, scope: Scope) -> OwnerProfile:
        """作用域里那位主人的资料。"""
        ...


class OwnerBootstrap(Protocol):
    """本机开通与找回：只在本机进程里用，不开 HTTP。"""

    async def setup_link(self) -> str | None:
        """开通链接；已有主人时 None。"""
        ...

    async def reset_link(self, email: str) -> str:
        """给这个邮箱的主人造一条找回链接。"""
        ...
