"""连接的规则：目录、命名、能力开关、增量授权与正本的取舍。纯函数，不碰 IO。"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Literal, get_args

from ulid import ULID

from server.contexts.connections.domain.models import (
    Capability,
    CapabilityKind,
    Connection,
    NeedsAuthorization,
    NeedsVerification,
    OAuthProvider,
    Primaries,
    Provider,
    SendKind,
    WriteMode,
)
from server.kernel.connectors.sources import PrimaryKind
from server.kernel.errors import InvalidRequestError

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

_BASE: tuple[tuple[CapabilityKind, bool, WriteMode], ...] = (
    ("calendar", True, "self_only"),
    ("todo", True, "self_only"),
    ("contact", True, "none"),
    ("mail", True, "none"),
    ("doc", True, "none"),
)

CATALOG: Mapping[Provider, tuple[tuple[CapabilityKind, bool, WriteMode], ...]] = {
    "google": _BASE,
    "feishu": (*_BASE, ("message", True, "none"), ("self_message", False, "self_only")),
    "search-key": (("search", True, "none"),),
}
"""每家有哪些能力：（种类，能读，写的范围）。"""

DEFAULT_KINDS: Mapping[OAuthProvider, frozenset[CapabilityKind]] = {
    "google": frozenset({"calendar", "todo", "contact"}),
    "feishu": frozenset({"calendar", "todo", "contact", "self_message"}),
}
"""首次连接默认授权并打开的能力；其余（邮件、文档、消息）走增量授权。"""

Row = tuple[CapabilityKind, bool, WriteMode]
"""目录里的一行：（种类，能读，写的范围）。"""

SEND_KINDS: frozenset[SendKind] = frozenset({"mail_send", "message_send", "calendar_invite"})
"""第二版的三种发送能力；都不在 ``DEFAULT_KINDS`` 里，主人自己打开、走增量授权。"""

SEND_CATALOG: Mapping[Provider, tuple[Row, ...]] = {
    "google": (("mail_send", False, "others"), ("calendar_invite", False, "others")),
    "feishu": (("mail_send", False, "others"), ("message_send", False, "others"),
               ("calendar_invite", False, "others")),
    "search-key": (),
}
"""第二版对外段开着时每家多出的发送能力（N1 稿第 5.6 节）；Google 不做发消息。"""


@dataclass(frozen=True)
class SendPolicy:
    """第二版发送能力的开关（组合根按配置注入）。

    Attributes:
        active: 第二版对外段生效没有；为假时三种发送能力不在目录里，一切同第一版。
        google_mail_send: Google 发信（``gmail.send``）的应用验证通过没有；为假时打开它抛
            ``NeedsVerification``。
    """

    active: bool = False
    google_mail_send: bool = False

    def catalog(self, provider: Provider) -> tuple[Row, ...]:
        """这家现在的能力目录：第一版的，加上段开着时的发送能力。"""
        return CATALOG[provider] + (SEND_CATALOG[provider] if self.active else ())

    def kinds(self, provider: Provider) -> frozenset[CapabilityKind]:
        """这家现在目录里的能力种类。"""
        return frozenset(kind for kind, _, _ in self.catalog(provider))

    def needs_verification(self, provider: Provider, kind: CapabilityKind) -> bool:
        """这一类是不是要等应用验证（段开着、Google 发信、还没验证）。"""
        return (self.active and provider == "google" and kind == "mail_send"
                and not self.google_mail_send)

    def check_openable(self, provider: Provider, kinds: frozenset[CapabilityKind]) -> None:
        """要打开或授权的类里有要等验证的就抛 ``NeedsVerification``。"""
        if any(self.needs_verification(provider, kind) for kind in kinds):
            raise NeedsVerification("Google 发信要等应用验证通过才能打开；现在发邮件请用飞书邮箱")

    def padded(self, conn: Connection) -> Connection:
        """旧连接文档读出后按目录补齐：缺的能力补成未授权、未打开；已有的原样不动、不删。"""
        have = {c.kind for c in conn.capabilities}
        missing = tuple(Capability(kind=kind, reads=reads, writes=writes, enabled=False,
                                   granted=False)
                        for kind, reads, writes in self.catalog(conn.provider)
                        if kind not in have)
        return conn if not missing else replace(conn, capabilities=conn.capabilities + missing)

    def shown(self, conn: Connection) -> tuple[Capability, ...]:
        """给主人看的能力：补齐后只留目录里的（段关着时发送能力不出现，第一版形状逐字不变）。"""
        known = self.kinds(conn.provider)
        return tuple(c for c in self.padded(conn).capabilities if c.kind in known)


SEND_OFF = SendPolicy()
"""第二版对外段关着：一切同第一版。"""

PRIMARY_KINDS: tuple[PrimaryKind, ...] = get_args(PrimaryKind)
"""要定正本的种类。"""


def has_oauth_tokens(conn: Connection) -> bool:
    """这个连接有没有走 OAuth 的令牌可向对方撤销（搜索密钥没有）。"""
    return conn.provider in DEFAULT_KINDS


def new_connection_id() -> str:
    """新连接 id：``con_`` 加 ULID。"""
    return f"con_{ULID()}"


def secret_name(connection_id: str, kind: Literal["access", "refresh", "apikey"]) -> str:
    """连接的密钥名：``conn-<ULID 小写>-<kind>``（去掉 ``con_`` 前缀，下划线不合密钥名规则）。"""
    return f"conn-{connection_id.removeprefix('con_').lower()}-{kind}"


def attempt_secret_name(attempt_id: str) -> str:
    """授权尝试存 ``code_verifier`` 的密钥名。"""
    return f"conn-att-{attempt_id[:40]}"


def source_id(provider: str, kind: str) -> str:
    """来源 id：``<provider>.<kind>``。"""
    return f"{provider}.{kind}"


def capabilities_for(provider: Provider, granted: frozenset[CapabilityKind],
                     enabled: frozenset[CapabilityKind], *,
                     policy: SendPolicy = SEND_OFF) -> tuple[Capability, ...]:
    """按目录造这家的能力清单；没授权的不可能是打开的。"""
    return tuple(
        Capability(kind=kind, reads=reads, writes=writes,
                   enabled=kind in enabled and kind in granted, granted=kind in granted)
        for kind, reads, writes in policy.catalog(provider))


def _check_in_catalog(conn: Connection, kinds: frozenset[CapabilityKind],
                      policy: SendPolicy) -> None:
    """有任何一类不在这家（现在）的目录里就抛 ``InvalidRequestError``。"""
    unknown = sorted(kinds - policy.kinds(conn.provider))
    if unknown:
        raise InvalidRequestError(f"{conn.provider} 没有这些能力：{', '.join(unknown)}")


def with_capability(conn: Connection, kind: CapabilityKind, enabled: bool, *,
                    policy: SendPolicy = SEND_OFF) -> Connection:
    """开或关一类能力。

    不在目录里抛 ``InvalidRequestError``；打开要等应用验证的抛 ``NeedsVerification``；
    打开没授权的抛 ``NeedsAuthorization``。旧连接文档先按目录补齐再改。
    """
    _check_in_catalog(conn, frozenset({kind}), policy)
    if enabled:
        policy.check_openable(conn.provider, frozenset({kind}))
    conn = policy.padded(conn)
    caps: list[Capability] = []
    for cap in conn.capabilities:
        if cap.kind == kind:
            if enabled and not cap.granted:
                raise NeedsAuthorization("这一类还没授权：请先在连接里加上它")
            cap = replace(cap, enabled=enabled)
        caps.append(cap)
    return replace(conn, capabilities=tuple(caps))


def merge_grant(conn: Connection, *, kinds: frozenset[CapabilityKind],
                scopes: tuple[str, ...], policy: SendPolicy = SEND_OFF) -> Connection:
    """增量授权：这些类标已授权并打开，授权范围并集（保序），状态回 ``active``。

    旧连接文档先按目录补齐（第二版的发送能力补成未授权未开），再标这次授权的类。
    """
    _check_in_catalog(conn, kinds, policy)
    conn = policy.padded(conn)
    caps = tuple(replace(c, granted=True, enabled=True) if c.kind in kinds else c
                 for c in conn.capabilities)
    merged = tuple(dict.fromkeys((*conn.granted_scopes, *scopes)))
    return replace(conn, capabilities=caps, granted_scopes=merged, status="active")


def _enabled_kinds(conn: Connection) -> set[CapabilityKind]:
    """这个连接上打开着的能力种类。"""
    return {c.kind for c in conn.capabilities if c.enabled}


def primaries_after_connect(
    p: Primaries, conn: Connection,
) -> tuple[Primaries, tuple[PrimaryKind, ...], tuple[PrimaryKind, ...]]:
    """连上一家后的正本：该类还没有正本就自动设上；别家已是正本、这家也有该类的，留给主人定。"""
    enabled = _enabled_kinds(conn)
    new = p
    auto: list[PrimaryKind] = []
    ask: list[PrimaryKind] = []
    for kind in PRIMARY_KINDS:
        if kind not in enabled:
            continue
        current: str | None = getattr(p, kind)
        if current is None:
            new = replace(new, **{kind: conn.id})
            auto.append(kind)
        elif current != conn.id:
            ask.append(kind)
    return new, tuple(auto), tuple(ask)


def primaries_after_disconnect(
    p: Primaries, removed: str, remaining: Sequence[Connection],
) -> tuple[Primaries, tuple[PrimaryKind, ...]]:
    """断开一家后的正本：它是正本的类换成余下里连得最早且该类打开着的一家，没有就空。"""
    new = p
    changed: list[PrimaryKind] = []
    ordered = sorted(remaining, key=lambda c: c.connected_at)
    for kind in PRIMARY_KINDS:
        if getattr(p, kind) != removed:
            continue
        heir = next((c.id for c in ordered if kind in _enabled_kinds(c)), None)
        new = replace(new, **{kind: heir})
        changed.append(kind)
    return new, tuple(changed)
