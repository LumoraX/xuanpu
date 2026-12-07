"""主人目录的领域模型：纯数据与有效期常量，不碰任何 IO。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal

from server.kernel.errors import InvalidRequestError

if TYPE_CHECKING:
    from collections.abc import Mapping

    from server.kernel.scope import OwnerId

OwnerStatus = Literal["active", "erasing", "erased"]
OwnerKind = Literal["person", "organization"]
"""主人的类型：个人，或组织玄圃（契约稿 W4-0 第 3.1 节；同表同隔离，机制零分叉）。"""
LoginKind = Literal["password", "google", "feishu"]
TokenPurpose = Literal["verify_email", "reset_password", "setup", "invite"]
ClientKind = Literal["web", "desktop"]

VERIFY_TTL = timedelta(hours=24)
RESET_TTL = timedelta(hours=1)
SETUP_TTL = timedelta(hours=24)
INVITE_TTL = timedelta(days=7)
OAUTH_TTL = timedelta(minutes=10)
TOUCH_INTERVAL = timedelta(minutes=5)

_MAX_EMAIL = 254


@dataclass(frozen=True)
class Owner:
    """一位主人。``created_at`` 在注销墓碑上为空；``kind`` 是个人或组织（组织无口令凭据与登录会话）。"""

    owner_id: OwnerId
    status: OwnerStatus
    created_at: datetime | None
    erased_at: datetime | None = None
    kind: OwnerKind = "person"


@dataclass(frozen=True)
class LoginMethod:
    """一种登录方式；``email`` 是这种方式带来的邮箱（口令方式等于 ``subject``）。"""

    owner_id: OwnerId
    kind: LoginKind
    subject: str
    verified_at: datetime | None
    created_at: datetime
    password_hash: str | None = field(default=None, repr=False)
    email: str | None = None
    failed_count: int = 0
    locked_until: datetime | None = None


@dataclass(frozen=True)
class AuthSession:
    """一条登录会话；库里只存令牌的摘要。"""

    token_hash: str
    owner_id: OwnerId
    client: ClientKind
    created_at: datetime
    expires_at: datetime
    last_seen_at: datetime


@dataclass(frozen=True)
class OneTimeToken:
    """一次性令牌：验证邮件、重置口令、设置、邀请；兑现即删。"""

    token_hash: str
    purpose: TokenPurpose
    expires_at: datetime
    email: str | None = None
    owner_id: OwnerId | None = None
    payload: Mapping[str, Any] = field(default_factory=dict, repr=False)


@dataclass(frozen=True)
class OAuthAttempt:
    """一次进行中的 OAuth 登录尝试。"""

    state_hash: str
    provider: Literal["google", "feishu"]
    code_verifier: str = field(repr=False)
    nonce: str
    intent: Literal["login", "link"]
    return_to: str
    expires_at: datetime
    link_owner_id: OwnerId | None = None
    setup_token_hash: str | None = None


def parse_owner_kind(raw: object) -> OwnerKind:
    """库里读出的主人类型转 ``OwnerKind``；不认得的取值是坏数据，抛 ``ValueError``（不悄悄当个人）。"""
    if raw == "person":
        return "person"
    if raw == "organization":
        return "organization"
    raise ValueError(f"不认得的主人类型：{raw!r}")


def normalize_email(raw: str) -> str:
    """去两端空白、转小写；不像邮箱的抛 ``InvalidRequestError``。"""
    email = raw.strip().lower()
    if not email or "@" not in email or email.startswith("@") or email.endswith("@") \
            or len(email) > _MAX_EMAIL:
        raise InvalidRequestError("邮箱格式不对")
    return email


__all__ = [
    "INVITE_TTL", "OAUTH_TTL", "RESET_TTL", "SETUP_TTL", "TOUCH_INTERVAL", "VERIFY_TTL",
    "AuthSession", "ClientKind", "LoginKind", "LoginMethod", "OAuthAttempt", "OneTimeToken",
    "Owner", "OwnerKind", "OwnerStatus", "TokenPurpose", "normalize_email", "parse_owner_kind",
]
