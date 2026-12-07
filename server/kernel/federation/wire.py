"""互联的线上格式与 Ed25519 签名纯函数（W4-0 契约稿第 5 节，冻结）。

签名覆盖的字节必须各实现一致，否则同机、跨机两个玄圃互相验不过，所以与端口一起冻结在这里：

- 规范 JSON：键按字典序、无空白、UTF-8 原样（``ensure_ascii=False``）；时间是带时区的 ISO 8601。
- 信封签的是去掉 ``signature`` 之后的全部字段；邀请签的是去掉 ``org_signature`` 之后的全部字段。
- 公钥写作 ``ed25519:`` 加 32 字节原始公钥的 base64url（不带填充）；签名同样是 base64url。

本模块不碰 IO，不持有私钥：私钥由调用方（O1 的身份存储、测试假实现）按原始 32 字节交进来。
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
from datetime import datetime
from typing import TYPE_CHECKING, Any, cast

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)

from server.kernel.federation.ports import (
    FEDERATION_TOPICS,
    BindingId,
    FederationEnvelope,
    MembershipBinding,
    OrgInvite,
    PeerId,
    PeerNode,
)
from server.kernel.owner.domain import parse_owner_kind
from server.kernel.scope import OwnerId

if TYPE_CHECKING:
    from collections.abc import Mapping

    from server.kernel.federation.ports import FederationTopic

KEY_PREFIX = "ed25519:"
"""公钥文本的前缀。"""


def _b64(raw: bytes) -> str:
    """base64url，去掉填充。"""
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    """解 base64url（补回填充）；格式不对抛 ``ValueError``。"""
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (binascii.Error, ValueError) as exc:
        raise ValueError(f"不是合法的 base64url：{exc}") from exc


def canonical_json(data: Mapping[str, Any]) -> bytes:
    """规范 JSON 字节：键排序、无空白、UTF-8；取值不是 JSON 能表示的抛 ``TypeError``。"""
    return json.dumps(dict(data), sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode("utf-8")


def generate_private_key() -> bytes:
    """新生成一把 Ed25519 私钥，交回 32 字节原始私钥。"""
    return Ed25519PrivateKey.generate().private_bytes(
        Encoding.Raw, PrivateFormat.Raw, NoEncryption())


def public_key_of(private_raw: bytes) -> str:
    """原始私钥对应的公钥文本 ``ed25519:<base64url>``。"""
    public = Ed25519PrivateKey.from_private_bytes(private_raw).public_key()
    return KEY_PREFIX + _b64(public.public_bytes(Encoding.Raw, PublicFormat.Raw))


def peer_id_for(public_key: str) -> PeerId:
    """公钥指纹（SHA-256）的 Base32 前 26 位，加 ``peer_``。"""
    digest = hashlib.sha256(_public_raw(public_key)).digest()
    return PeerId("peer_" + base64.b32encode(digest).decode("ascii")[:26].lower())


def _public_raw(public_key: str) -> bytes:
    """公钥文本转 32 字节原始公钥；前缀或长度不对抛 ``ValueError``。"""
    if not public_key.startswith(KEY_PREFIX):
        raise ValueError(f"公钥要以 {KEY_PREFIX!r} 开头")
    raw = _unb64(public_key[len(KEY_PREFIX):])
    if len(raw) != 32:
        raise ValueError("Ed25519 公钥必须是 32 字节")
    return raw


def sign_bytes(private_raw: bytes, data: bytes) -> str:
    """用原始私钥签 ``data``，交回 base64url 签名。"""
    return _b64(Ed25519PrivateKey.from_private_bytes(private_raw).sign(data))


def verify_signature(public_key: str, data: bytes, signature: str) -> bool:
    """验签：签名对得上为真；公钥或签名格式不对、签名不符都为假（验签的定义如此，不是吞错）。"""
    try:
        key = Ed25519PublicKey.from_public_bytes(_public_raw(public_key))
        key.verify(_unb64(signature), data)
    except (ValueError, InvalidSignature):
        return False
    return True


def peer_to_wire(peer: PeerNode) -> dict[str, Any]:
    """``PeerNode`` 转线上字典。"""
    return {"owner_id": str(peer.owner_id), "kind": peer.kind, "display_name": peer.display_name,
            "public_key": peer.public_key, "endpoint": peer.endpoint}


def peer_from_wire(data: Mapping[str, Any]) -> PeerNode:
    """线上字典转 ``PeerNode``；缺键抛 ``KeyError``，类型不认得抛 ``ValueError``。"""
    return PeerNode(OwnerId(str(data["owner_id"])), parse_owner_kind(data["kind"]),
                    str(data["display_name"]), str(data["public_key"]), str(data["endpoint"]))


def _time(text: object) -> datetime:
    """ISO 8601 文本转带时区的时间；不带时区抛 ``ValueError``。"""
    value = datetime.fromisoformat(str(text))
    if value.tzinfo is None:
        raise ValueError("互联里的时间必须带时区")
    return value


def invite_to_wire(invite: OrgInvite) -> dict[str, Any]:
    """``OrgInvite`` 转线上字典（含签名）。"""
    return {"invite_id": invite.invite_id, "org_peer": peer_to_wire(invite.org_peer),
            "role": invite.role, "issued_at": invite.issued_at.isoformat(),
            "expires_at": invite.expires_at.isoformat(), "org_signature": invite.org_signature}


def invite_from_wire(data: Mapping[str, Any]) -> OrgInvite:
    """线上字典转 ``OrgInvite``；角色不是 ``member`` 抛 ``ValueError``。"""
    if data["role"] != "member":
        raise ValueError("邀请的角色只能是 member")
    return OrgInvite(str(data["invite_id"]), peer_from_wire(data["org_peer"]), "member",
                     _time(data["issued_at"]), _time(data["expires_at"]),
                     str(data["org_signature"]))


def invite_signing_bytes(invite: OrgInvite) -> bytes:
    """邀请要签的字节：去掉 ``org_signature`` 后的规范 JSON。"""
    body = invite_to_wire(invite)
    del body["org_signature"]
    return canonical_json(body)


def binding_to_wire(binding: MembershipBinding) -> dict[str, Any]:
    """``MembershipBinding`` 转线上字典。"""
    return {
        "binding_id": str(binding.binding_id), "org_owner_id": str(binding.org_owner_id),
        "member_owner_id": str(binding.member_owner_id), "role": binding.role,
        "org_peer": peer_to_wire(binding.org_peer), "member_peer": peer_to_wire(binding.member_peer),
        "state": binding.state, "compartment_id": binding.compartment_id,
        "joined_at": binding.joined_at.isoformat(),
        "exited_at": binding.exited_at.isoformat() if binding.exited_at else None,
    }


def binding_from_wire(data: Mapping[str, Any]) -> MembershipBinding:
    """线上字典转 ``MembershipBinding``；角色或状态不认得抛 ``ValueError``。"""
    if data["role"] not in ("admin", "member") or data["state"] not in ("active", "exited"):
        raise ValueError("绑定的角色或状态不认得")
    exited = data.get("exited_at")
    return MembershipBinding(
        BindingId(str(data["binding_id"])), OwnerId(str(data["org_owner_id"])),
        OwnerId(str(data["member_owner_id"])), data["role"], peer_from_wire(data["org_peer"]),
        peer_from_wire(data["member_peer"]), data["state"], str(data["compartment_id"]),
        _time(data["joined_at"]), _time(exited) if exited is not None else None)


def envelope_to_wire(envelope: FederationEnvelope) -> dict[str, Any]:
    """``FederationEnvelope`` 转线上字典（含签名）。"""
    return {"envelope_id": envelope.envelope_id, "binding_id": str(envelope.binding_id),
            "sender_key": envelope.sender_key, "recipient_key": envelope.recipient_key,
            "topic": envelope.topic, "payload": dict(envelope.payload),
            "sent_at": envelope.sent_at.isoformat(), "nonce": envelope.nonce,
            "signature": envelope.signature}


def envelope_from_wire(data: Mapping[str, Any]) -> FederationEnvelope:
    """线上字典转 ``FederationEnvelope``；主题不认得、载荷不是对象抛 ``ValueError``。"""
    topic = data["topic"]
    if topic not in FEDERATION_TOPICS:
        raise ValueError(f"不认得的互联主题 {topic!r}")
    payload = data["payload"]
    if not isinstance(payload, dict):
        raise ValueError("信封的载荷必须是 JSON 对象")
    return FederationEnvelope(
        str(data["envelope_id"]), BindingId(str(data["binding_id"])), str(data["sender_key"]),
        str(data["recipient_key"]), cast("FederationTopic", topic), payload,
        _time(data["sent_at"]), str(data["nonce"]), str(data["signature"]))


def envelope_signing_bytes(envelope: FederationEnvelope) -> bytes:
    """信封要签的字节：去掉 ``signature`` 后的规范 JSON。"""
    body = envelope_to_wire(envelope)
    del body["signature"]
    return canonical_json(body)


__all__ = [
    "KEY_PREFIX", "binding_from_wire", "binding_to_wire", "canonical_json",
    "envelope_from_wire", "envelope_signing_bytes", "envelope_to_wire", "generate_private_key",
    "invite_from_wire", "invite_signing_bytes", "invite_to_wire", "peer_from_wire", "peer_id_for",
    "peer_to_wire", "public_key_of", "sign_bytes", "verify_signature",
]
