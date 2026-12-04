"""连接的领域模型：冻结 dataclass，时间一律带时区，``to_body`` / ``from_body`` 与文档互转。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal, Self

from server.kernel.errors import InvalidRequestError

Provider = Literal["google", "feishu", "search-key"]
"""连接的来源；``search-model`` 不建连接文档。"""

OAuthProvider = Literal["google", "feishu"]
"""走 OAuth 的来源。"""

CapabilityKind = Literal[
    "calendar", "todo", "contact", "mail", "doc", "message", "self_message", "search",
    "mail_send", "message_send", "calendar_invite"]
"""一个连接上可开关的能力种类；后三种是第二版的发送能力（N1 稿第 5.6 节），段关着时不出现。"""

SendKind = Literal["mail_send", "message_send", "calendar_invite"]
"""第二版的三种发送能力：发邮件、以主人身份发消息、发与回会议邀请。"""

WriteMode = Literal["none", "self_only", "others"]
"""写的范围：不写、只改主人自己一个人的、替主人对别人发声（第二版发送能力）。"""
ConnectionStatus = Literal["active", "needs_reauth", "revoked"]


class NeedsAuthorization(InvalidRequestError):  # noqa: N818 —— 名字由计划定
    """要打开的能力对方还没授权：要先走增量授权。"""

    code = "needs_authorization"


class NeedsVerification(InvalidRequestError):  # noqa: N818 —— 名字由 N1 稿定
    """这家的这类能力要等平台的应用验证通过才能打开（Google 发信，N1 稿第 5.6 节）。"""

    code = "needs_verification"


def stamp(at: datetime) -> str:
    """时间转 UTC 的 ISO 字符串；不带时区抛 ``ValueError``（同值字符串可直接排序）。"""
    if at.tzinfo is None:
        raise ValueError("时间必须带时区")
    return at.astimezone(UTC).isoformat()


def _opt_stamp(at: datetime | None) -> str | None:
    """可空时间转字符串。"""
    return None if at is None else stamp(at)


def _parse(value: str) -> datetime:
    """解析带时区的 ISO 字符串。"""
    at = datetime.fromisoformat(value)
    if at.tzinfo is None:
        raise ValueError(f"文档里的时间不带时区：{value!r}")
    return at


def _opt_parse(value: str | None) -> datetime | None:
    """可空的 ISO 字符串转时间。"""
    return None if value is None else _parse(value)


@dataclass(frozen=True)
class Capability:
    """一个连接上的一类能力。

    Attributes:
        kind: 能力种类。
        reads: 能不能读。
        writes: 写的范围：``none`` 不写，``self_only`` 只改主人自己一个人的，
            ``others`` 替主人对别人发声（第二版发送能力）。
        enabled: 主人有没有打开。
        granted: 对方授权里有没有（增量授权用）。
    """

    kind: CapabilityKind
    reads: bool
    writes: WriteMode
    enabled: bool
    granted: bool

    def to_body(self) -> dict[str, Any]:
        """转文档体。"""
        return {"kind": self.kind, "reads": self.reads, "writes": self.writes,
                "enabled": self.enabled, "granted": self.granted}

    @classmethod
    def from_body(cls, body: dict[str, Any]) -> Self:
        """从文档体还原。"""
        return cls(kind=body["kind"], reads=body["reads"], writes=body["writes"],
                   enabled=body["enabled"], granted=body["granted"])


@dataclass(frozen=True)
class Connection:
    """主人和一家外部平台的一个连接（每家最多一个）。

    ``secret_refs`` 只存密钥名，令牌本身在密钥保管库里；``refresh_lease_until`` 是刷新令牌的租约。
    """

    id: str
    provider: Provider
    account: str
    owner_external_ids: tuple[str, ...]
    status: ConnectionStatus
    capabilities: tuple[Capability, ...]
    granted_scopes: tuple[str, ...]
    secret_refs: tuple[str, ...]
    connected_at: datetime
    last_ok_at: datetime | None
    access_expires_at: datetime | None = None
    refresh_lease_until: datetime | None = None

    def to_body(self) -> dict[str, Any]:
        """转文档体。"""
        return {
            "provider": self.provider, "account": self.account,
            "owner_external_ids": list(self.owner_external_ids), "status": self.status,
            "capabilities": [c.to_body() for c in self.capabilities],
            "granted_scopes": list(self.granted_scopes),
            "secret_refs": list(self.secret_refs),
            "connected_at": stamp(self.connected_at),
            "last_ok_at": _opt_stamp(self.last_ok_at),
            "access_expires_at": _opt_stamp(self.access_expires_at),
            "refresh_lease_until": _opt_stamp(self.refresh_lease_until),
        }

    @classmethod
    def from_body(cls, body: dict[str, Any], *, id: str) -> Self:
        """从文档体还原；``id`` 是文档 id。"""
        return cls(
            id=id, provider=body["provider"], account=body["account"],
            owner_external_ids=tuple(body["owner_external_ids"]), status=body["status"],
            capabilities=tuple(Capability.from_body(c) for c in body["capabilities"]),
            granted_scopes=tuple(body["granted_scopes"]),
            secret_refs=tuple(body["secret_refs"]),
            connected_at=_parse(body["connected_at"]),
            last_ok_at=_opt_parse(body["last_ok_at"]),
            access_expires_at=_opt_parse(body.get("access_expires_at")),
            refresh_lease_until=_opt_parse(body.get("refresh_lease_until")),
        )


@dataclass(frozen=True)
class Primaries:
    """每类以哪一家为准（存连接 id）；没有就是 None。"""

    calendar: str | None = None
    todo: str | None = None
    contact: str | None = None

    def to_body(self) -> dict[str, Any]:
        """转文档体。"""
        return {"calendar": self.calendar, "todo": self.todo, "contact": self.contact}

    @classmethod
    def from_body(cls, body: dict[str, Any]) -> Self:
        """从文档体还原。"""
        return cls(calendar=body.get("calendar"), todo=body.get("todo"),
                   contact=body.get("contact"))


@dataclass(frozen=True)
class SearchSettings:
    """搜索设置：开不开、走哪一家。"""

    enabled: bool = True
    provider: Literal["search-model", "search-key"] = "search-model"

    def to_body(self) -> dict[str, Any]:
        """转文档体。"""
        return {"enabled": self.enabled, "provider": self.provider}

    @classmethod
    def from_body(cls, body: dict[str, Any]) -> Self:
        """从文档体还原。"""
        return cls(enabled=body["enabled"], provider=body["provider"])


@dataclass(frozen=True)
class OAuthAttempt:
    """一次进行中的授权尝试；``id`` 是 state 的哈希，``browser_hash`` 绑定发起的浏览器。"""

    id: str
    provider: OAuthProvider
    kinds: tuple[CapabilityKind, ...]
    browser_hash: str | None
    created_at: datetime
    expires_at: datetime

    def to_body(self) -> dict[str, Any]:
        """转文档体。"""
        return {"provider": self.provider, "kinds": list(self.kinds),
                "browser_hash": self.browser_hash,
                "created_at": stamp(self.created_at), "expires_at": stamp(self.expires_at)}

    @classmethod
    def from_body(cls, body: dict[str, Any], *, id: str) -> Self:
        """从文档体还原；``id`` 是文档 id。"""
        return cls(id=id, provider=body["provider"], kinds=tuple(body["kinds"]),
                   browser_hash=body["browser_hash"],
                   created_at=_parse(body["created_at"]),
                   expires_at=_parse(body["expires_at"]))
