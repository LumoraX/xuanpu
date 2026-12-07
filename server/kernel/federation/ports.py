"""互联的端口与值类型（W4-0 契约稿第 5 节，冻结；真实现：O1）。

签名身份 ``FederationIdentity``、发件箱 ``FederationOutbox``、收件箱 ``FederationInbox``、
成员绑定登记 ``MembershipRegistry``，以及它们交换的值类型与四个错误。签名覆盖的字节怎么算
（规范 JSON）在 ``server.kernel.federation.wire``，各实现必须用它，互相才验得过。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, NewType, Protocol

from server.kernel.errors import AuthenticationError, PermissionDeniedError

if TYPE_CHECKING:
    from collections.abc import Mapping
    from datetime import datetime

    from server.kernel.owner.domain import OwnerKind
    from server.kernel.scope import OwnerId, Scope

PeerId = NewType("PeerId", str)
"""对等方标识：``peer_`` 加公钥指纹的前 26 位 Base32。"""

BindingId = NewType("BindingId", str)
"""成员绑定标识：``bnd_`` 加 ULID。"""

FederationTopic = Literal[
    "invite.accept", "member.leave", "directory.sync",
    "assignment.dispatch", "assignment.update", "assignment.deliver",
    "approval.request", "approval.decision", "cache.purge_request", "receipt.ack",
]
"""信封的主题；载荷形状按主题另定（``spec/federation/v1/``），绝不含私人隔间原文。"""

FEDERATION_TOPICS: tuple[str, ...] = (
    "invite.accept", "member.leave", "directory.sync",
    "assignment.dispatch", "assignment.update", "assignment.deliver",
    "approval.request", "approval.decision", "cache.purge_request", "receipt.ack",
)
"""``FederationTopic`` 的全部取值，按定义顺序（反序列化时核对用）。"""


class FederationSignatureInvalid(AuthenticationError):  # noqa: N818 —— 名字由契约稿定
    """签名验不过：信封或邀请被改过，或不是声称的那把钥匙签的。"""

    code = "federation_signature_invalid"


class ReplayDetected(AuthenticationError):  # noqa: N818 —— 名字由契约稿定
    """重放：同一发送方的 ``nonce`` 已经收过，或 ``sent_at`` 不在收件方时钟前后的时间窗内。"""

    code = "federation_replay"


class InviteExpired(PermissionDeniedError):  # noqa: N818 —— 名字由契约稿定
    """邀请已过期，或不是这家组织签发的（组织那边查不到）。"""

    code = "invite_expired"


class BindingInactive(PermissionDeniedError):  # noqa: N818 —— 名字由契约稿定
    """成员绑定不存在、已退出，或信封的发送方不是这条绑定的另一方。"""

    code = "binding_inactive"


@dataclass(frozen=True)
class PeerNode:
    """一个玄圃的公开互联身份。"""

    owner_id: OwnerId
    """本机已知时是本机主人；跨机远端只知公钥与地址时是远端声明的主人 id。"""
    kind: OwnerKind
    display_name: str
    public_key: str
    """``ed25519:`` 加原始公钥的 base64url（不带填充）。"""
    endpoint: str
    """``https://...``，或同机的 ``loopback://<owner_id>``。"""


@dataclass(frozen=True)
class OrgInvite:
    """组织签发的入伙邀请；``org_signature`` 是组织私钥对其规范 JSON 的签名。"""

    invite_id: str
    """``inv_`` 加 ULID。"""
    org_peer: PeerNode
    role: Literal["member"]
    """管理员只有创建者一位，不经邀请增设（ADR 0032 第 16 条）。"""
    issued_at: datetime
    expires_at: datetime
    org_signature: str


@dataclass(frozen=True)
class MembershipBinding:
    """组织与一位成员之间的绑定；两边各存一份，经信封同步，不互读对方的库。"""

    binding_id: BindingId
    org_owner_id: OwnerId
    member_owner_id: OwnerId
    role: Literal["admin", "member"]
    org_peer: PeerNode
    member_peer: PeerNode
    state: Literal["active", "exited"]
    compartment_id: str
    """个人侧对应的 ``realm_id``（管理员也有一个成员隔间）。"""
    joined_at: datetime
    exited_at: datetime | None = None


@dataclass(frozen=True)
class FederationEnvelope:
    """两玄圃之间的一封签名信。"""

    envelope_id: str
    """``fenv_`` 加 ULID；收件箱按它幂等（同一封重投只收一次）。"""
    binding_id: BindingId
    sender_key: str
    recipient_key: str
    topic: FederationTopic
    payload: dict[str, Any]
    sent_at: datetime
    nonce: str
    """16 字节随机数的 hex；配合 ``sent_at`` 前后 5 分钟防重放。"""
    signature: str
    """发送方私钥对 ``wire.envelope_signing_bytes`` 的 Ed25519 签名。"""


class FederationIdentity(Protocol):
    """每个玄圃一把 Ed25519 钥匙：私钥只在本主人名下，公钥随 ``PeerNode`` 公开。"""

    async def ensure_identity(self, scope: Scope) -> PeerNode:
        """取本主人的互联身份；还没有就生成一把钥匙（幂等，第二次交回同一把公钥）。"""
        ...

    async def sign(self, scope: Scope, data: bytes) -> str:
        """用本主人的私钥签 ``data``，交回 base64url 签名；还没有身份时先生成。"""
        ...

    def verify(self, public_key: str, data: bytes, signature: str) -> bool:
        """验签：签名对得上 ``public_key`` 与 ``data`` 时为真；格式不对也为假。"""
        ...


class FederationOutbox(Protocol):
    """发件箱：按绑定把载荷签名装封、投给另一方。"""

    async def send(self, scope: Scope, binding_id: BindingId, *,
                   topic: FederationTopic, payload: Mapping[str, Any],
                   idempotency_key: str) -> str:
        """发一封信，交回 ``envelope_id``；同一 ``idempotency_key`` 再发交回同一个 id、不重发。

        Raises:
            BindingInactive: 本主人名下没有这条绑定，或它已退出。
        """
        ...


class FederationInbox(Protocol):
    """收件箱：验签、防重放、核绑定，通过后在收件主人的事件日志里投出 ``EnvelopeReceived``。"""

    async def receive(self, envelope: FederationEnvelope) -> str:
        """收下一封信，交回 ``envelope_id``；同一 ``envelope_id`` 重投交回同一个 id、只收一次。

        Raises:
            NotFoundError: 本机没有 ``recipient_key`` 对应的玄圃。
            FederationSignatureInvalid: 签名验不过。
            ReplayDetected: ``nonce`` 已收过，或 ``sent_at`` 超出时间窗。
            BindingInactive: 绑定不存在、已退出，或发送方不是绑定的另一方。
            InviteExpired: ``invite.accept`` 带的邀请已过期或不是本组织签发的。
        """
        ...


class MembershipRegistry(Protocol):
    """成员绑定：组织签邀请、个人接受、任一方退出；每个方法只看调用方自己名下那一份。"""

    async def create_admin_binding(self, org_scope: Scope, *,
                                   admin_owner_id: OwnerId) -> MembershipBinding:
        """组织创建时给唯一管理员建绑定（``role="admin"``），交回组织这边的一份。"""
        ...

    async def issue_invite(self, org_scope: Scope, *, ttl_hours: int = 72) -> OrgInvite:
        """组织签发一份成员邀请；``org_scope`` 不是组织主人抛 ``InvalidRequestError``。"""
        ...

    async def accept_invite(self, member_scope: Scope, invite: OrgInvite) -> MembershipBinding:
        """个人主人接受邀请：验组织签名与有效期，经 ``invite.accept`` 信封与组织握手建绑定。

        Raises:
            FederationSignatureInvalid: 邀请被改过。
            InviteExpired: 邀请已过期。
        """
        ...

    async def leave(self, scope: Scope, binding_id: BindingId, *,
                    reason: str = "") -> MembershipBinding:
        """退出绑定：经 ``member.leave`` 信封告知另一方，两边都记为 ``exited``，交回本方一份。"""
        ...

    async def get_binding(self, scope: Scope, binding_id: BindingId) -> MembershipBinding | None:
        """本主人名下的一条绑定；别人的、没有的都交回 ``None``。"""
        ...

    async def list_bindings(self, scope: Scope, *,
                            state: Literal["active", "exited", "all"] = "active",
                            ) -> list[MembershipBinding]:
        """本主人名下的绑定，按加入时间排。"""
        ...


__all__ = [
    "FEDERATION_TOPICS", "BindingId", "BindingInactive", "FederationEnvelope",
    "FederationIdentity", "FederationInbox", "FederationOutbox", "FederationSignatureInvalid",
    "FederationTopic", "InviteExpired", "MembershipBinding", "MembershipRegistry", "OrgInvite",
    "PeerId", "PeerNode", "ReplayDetected",
]
