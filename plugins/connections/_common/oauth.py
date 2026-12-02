"""OAuth 的共用类型与 PKCE。各家（Google、飞书）各自实现 ``OAuthClient``。"""

from __future__ import annotations

import base64
import hashlib
import secrets
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence


@dataclass(frozen=True)
class OAuthApp:
    """平台在对方那边注册的应用。"""

    client_id: str
    client_secret: str = field(repr=False)
    redirect_uri: str


@dataclass(frozen=True)
class TokenSet:
    """换来或刷新来的令牌；``expires_in`` 是秒，对方没给就是 None。"""

    access_token: str = field(repr=False)
    refresh_token: str | None = field(repr=False)
    expires_in: int | None
    scopes: tuple[str, ...]


@dataclass(frozen=True)
class Identity:
    """令牌对应的账号：显示名与主人在对方那边的身份。"""

    account: str
    owner_ids: tuple[str, ...]


class InvalidGrant(Exception):  # noqa: N818 —— 对应 OAuth 的 invalid_grant
    """刷新令牌失效等不可恢复的授权错误：只能让主人重新授权。"""


class OAuthClient(Protocol):
    """某一家的 OAuth 对接。"""

    provider: str

    def scopes_for(self, kinds: Iterable[str]) -> tuple[str, ...]:
        """这些能力（calendar、todo……）要申请的授权范围。"""
        ...

    def authorize_url(self, app: OAuthApp, *, scopes: Sequence[str], state: str,
                      code_challenge: str) -> str:
        """主人去同意授权的地址。"""
        ...

    async def exchange_code(self, app: OAuthApp, *, code: str, code_verifier: str) -> TokenSet:
        """用回调的 ``code`` 换令牌。"""
        ...

    async def refresh(self, app: OAuthApp, refresh_token: str) -> TokenSet:
        """刷新；不可恢复抛 ``InvalidGrant``。"""
        ...

    async def revoke(self, app: OAuthApp, token: str) -> bool:
        """撤销；对方没有撤销接口返回 False。"""
        ...

    async def identity(self, access_token: str) -> Identity:
        """这个令牌是谁。"""
        ...


def pkce_pair() -> tuple[str, str]:
    """生成 PKCE 的 ``(code_verifier, code_challenge)``：S256，base64url 无填充。"""
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return verifier, challenge
