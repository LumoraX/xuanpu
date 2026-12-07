"""主人端口的假实现（规范第 7.6 节）：固定资料的 ``FakeOwnerProfiles`` 与 ``FakeOwnerBootstrap``。"""

from __future__ import annotations

import secrets
from dataclasses import replace
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from server.kernel.errors import NotFoundError
from server.kernel.owner.ports import OwnerProfile

if TYPE_CHECKING:
    from server.kernel.scope import Scope


class FakeOwnerProfiles:
    """每位主人默认同一套时区与语言；``set`` 改某位主人的资料。"""

    def __init__(self, *, timezone: str = "Asia/Shanghai", locale: str = "zh-CN",
                 display_name: str = "主人") -> None:
        """默认资料；时区必须是认得的 IANA 名。"""
        ZoneInfo(timezone)  # 认不得就在这里抛错，不留到用时
        self._defaults = {"timezone": timezone, "locale": locale, "display_name": display_name}
        self._overrides: dict[str, dict[str, Any]] = {}

    def set(self, owner_id: str, **changes: Any) -> None:
        """改某位主人的资料（字段同 ``OwnerProfile``）。"""
        if "timezone" in changes:
            ZoneInfo(changes["timezone"])
        unknown = set(changes) - {"display_name", "email", "locale", "timezone", "kind"}
        if unknown:
            raise ValueError(f"OwnerProfile 没有字段 {sorted(unknown)}")
        self._overrides.setdefault(owner_id, {}).update(changes)

    async def profile(self, scope: Scope) -> OwnerProfile:
        """作用域里那位主人的资料。"""
        base = OwnerProfile(owner_id=scope.owner_id, display_name=self._defaults["display_name"],
                            email=None, locale=self._defaults["locale"],
                            timezone=self._defaults["timezone"])
        return replace(base, **self._overrides.get(scope.owner_id, {}))


class FakeOwnerBootstrap:
    """本机开通与找回的假实现：还没主人时给开通链接，按邮箱给找回链接。"""

    def __init__(self, *, base_url: str = "http://localhost:8000",
                 emails: set[str] | None = None) -> None:
        """``emails`` 是已开通主人的邮箱；为空表示还没有主人。"""
        self.base_url = base_url
        self.emails: set[str] = set(emails or ())
        self.issued: list[str] = []

    async def setup_link(self) -> str | None:
        """已有主人时 None，否则造一条开通链接。"""
        if self.emails:
            return None
        link = f"{self.base_url}/setup?token={secrets.token_urlsafe(16)}"
        self.issued.append(link)
        return link

    async def reset_link(self, email: str) -> str:
        """给已开通的邮箱造一条找回链接；没有这个主人抛 ``NotFoundError``。"""
        if email not in self.emails:
            raise NotFoundError("没有用这个邮箱的主人")
        link = f"{self.base_url}/reset?token={secrets.token_urlsafe(16)}"
        self.issued.append(link)
        return link
