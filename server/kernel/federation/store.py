"""互联的存储集合常量、错误子类与通用文档辅助（O1，独占 6 个文档集合，零新 SQL 迁移）。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from server.kernel.errors import ConflictError, InvalidRequestError, PlatformError
from server.kernel.scope import Compartment, Label

if TYPE_CHECKING:
    from collections.abc import Mapping

    from server.kernel.federation.ports import FederationTopic, MembershipBinding, PeerNode
    from server.kernel.scope import OwnerId, Scope
    from server.kernel.storage.ports import Document, DocumentStore

COLL_IDENTITY = "federation.identity"
"""本主人的公开 ``PeerNode``（文档 id 固定为 ``self``）。"""

COLL_INVITE = "federation.invite"
"""组织签发的邀请记录（按 ``invite_id`` 存，含使用次数与撤回状态）。"""

COLL_BINDING = "federation.binding"
"""成员绑定记录（按 ``binding_id`` 存，组织与成员各自存自己名下的一份）。"""

COLL_OUTBOX = "federation.outbox"
"""发件箱投递记录（按 ``envelope_id`` 存，含幂等键、退避重试次数与终态）。"""

COLL_INBOX = "federation.inbox_message"
"""收件箱收下的签名信封详情（按 ``envelope_id`` 存，用于幂等与 O2/O3 消费）。"""

COLL_NONCE = "federation.nonce"
"""收件箱防重放 ``nonce`` 记录（按 ``<peer_id>:<nonce>`` 存，超 2 倍时间窗后定期清理）。"""

IDENTITY_DOC_ID = "self"
"""``federation.identity`` 集合里的唯一文档 id。"""

PRIVATE_KEY_SECRET_NAME = "fed-ed25519-private"
"""Ed25519 原始私钥在主人影子租户 ``SecretVault`` 中的密钥名。"""

SYSTEM_LABEL = Label(Compartment.private(), "owner")
"""互联内部元数据文档标签（私人隔间，非外来内容）。"""

_PAGE_SIZE = 200


class InviteConsumed(ConflictError):  # noqa: N818 —— 与 ports.py 互联错误命名一致
    """单次或限次邀请已用尽，不能再次接受。"""

    code = "invite_consumed"


class FederationEndpointRefused(InvalidRequestError):  # noqa: N818 —— 同上
    """远端互联地址不合安全要求（非 https、内网/回环/云元数据地址或 DNS 指向私网）。"""

    code = "federation_endpoint_refused"


class FederationDeliveryError(PlatformError):
    """远端传输瞬时失败（网络断开、超时或远端 5xx），发件箱应按指数退避重试。"""

    code = "federation_delivery_error"
    status = 502


def counterpart_of(owner_id: OwnerId, binding: MembershipBinding) -> PeerNode:
    """绑定中相对于 ``owner_id`` 的另一方公开身份。"""
    return binding.member_peer if owner_id == binding.org_owner_id else binding.org_peer


def summary_for(verb: str, topic: FederationTopic) -> str:
    """构造事件日志用的简短摘要（≤ 200 字，绝不含载荷正文）。"""
    text = f"{verb} {topic}"
    return text[:200]


async def all_documents(
    docs: DocumentStore,
    scope: Scope,
    collection: str,
    *,
    where: Mapping[str, Any] | None = None,
    order_by: str | None = None,
) -> list[Document]:
    """翻页读取一个集合里满足条件的全部文档。"""
    items: list[Document] = []
    after: str | None = None
    while True:
        page = await docs.query(
            scope, collection, where=where, order_by=order_by, limit=_PAGE_SIZE, after=after,
        )
        items.extend(page.items)
        if page.next_after is None:
            return items
        after = page.next_after


__all__ = [
    "COLL_BINDING",
    "COLL_IDENTITY",
    "COLL_INBOX",
    "COLL_INVITE",
    "COLL_NONCE",
    "COLL_OUTBOX",
    "IDENTITY_DOC_ID",
    "PRIVATE_KEY_SECRET_NAME",
    "SYSTEM_LABEL",
    "FederationDeliveryError",
    "FederationEndpointRefused",
    "InviteConsumed",
    "all_documents",
    "counterpart_of",
    "summary_for",
]
