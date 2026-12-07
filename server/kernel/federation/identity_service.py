"""Ed25519 签名身份真实现（O1）：私钥存主人的 ``SecretVault``，公开身份落 ``federation.identity``。

每位主人（个人或组织）首次启用互联时生成一把 Ed25519 密钥对：
- 私钥以原始 32 字节的 base64url 存于该主人影子租户（``tenant_id = owner_id``）的
  ``SecretVault``，密钥名固定为 ``fed-ed25519-private``；绝不落文档、不进日志与明文导出包；
- 公开 ``PeerNode`` 存于该主人自己的 ``federation.identity`` 集合（文档 id ``self``），并在同一事务内
  发出 ``federation.IdentityCreated``；
- ``find_owner_by_public_key`` 通过内存缓存与 ``Storage.owners()`` + ``ScopeIssuer.system`` 逐主人查询
  定位收件玄圃，绝不跨 ``owner_id`` 直读存储。
"""

from __future__ import annotations

import base64
import binascii
from typing import TYPE_CHECKING

import anyio

from server.kernel.errors import SecretMissingError
from server.kernel.federation import wire
from server.kernel.federation.events import IdentityCreated
from server.kernel.federation.ports import PeerNode
from server.kernel.federation.store import (
    COLL_IDENTITY,
    IDENTITY_DOC_ID,
    PRIVATE_KEY_SECRET_NAME,
    SYSTEM_LABEL,
)
from server.kernel.scope import OwnerInactive
from server.kernel.storage.ports import VersionConflict

if TYPE_CHECKING:
    from collections.abc import Callable

    from server.kernel.owner.ports import OwnerProfiles
    from server.kernel.scope import OwnerId, Scope, ScopeIssuer
    from server.kernel.secrets import SecretVault
    from server.kernel.storage.ports import Storage


def _encode_private_key(raw: bytes) -> str:
    """32 字节原始私钥编码成无填充 base64url 文本。"""
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _decode_private_key(text: str) -> bytes:
    """base64url 私钥文本解回 32 字节原始私钥；格式或长度不对抛 ``ValueError``。"""
    try:
        raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (binascii.Error, ValueError) as exc:
        raise ValueError(f"互联私钥格式损坏：{exc}") from exc
    if len(raw) != 32:
        raise ValueError(f"Ed25519 私钥长度应为 32 字节，实际 {len(raw)}")
    return raw


def _default_endpoint(owner_id: OwnerId) -> str:
    """未配置公网地址时的默认端点：同机 ``loopback://<owner_id>``。"""
    return f"loopback://{owner_id}"


class VaultFederationIdentity:
    """满足 ``FederationIdentity`` 端口的真实现。"""

    def __init__(
        self,
        *,
        storage: Callable[[], Storage],
        vault: Callable[[], SecretVault],
        profiles: Callable[[], OwnerProfiles],
        issuer: Callable[[], ScopeIssuer],
        endpoint_for: Callable[[OwnerId], str] | None = None,
    ) -> None:
        """注入存储、密钥保管库、主人资料、作用域签发器与端点生成函数。"""
        self._storage = storage
        self._vault = vault
        self._profiles = profiles
        self._issuer = issuer
        self._endpoint_for = endpoint_for or _default_endpoint
        self._locks: dict[str, anyio.Lock] = {}
        self._key_to_owner: dict[str, OwnerId] = {}
        self._owner_to_key: dict[OwnerId, str] = {}

    def _lock_for(self, owner_id: OwnerId) -> anyio.Lock:
        """按主人取一把互斥锁，避免并发首次建身份时重复写私钥。"""
        key = str(owner_id)
        lock = self._locks.get(key)
        if lock is None:
            lock = anyio.Lock()
            self._locks[key] = lock
        return lock

    def _remember(self, peer: PeerNode) -> None:
        """更新「公钥 → 主人」内存路由缓存。"""
        self._key_to_owner[peer.public_key] = peer.owner_id
        self._owner_to_key[peer.owner_id] = peer.public_key

    def evict_owner(self, owner_id: OwnerId) -> None:
        """注销主人时清除其路由缓存。"""
        old_key = self._owner_to_key.pop(owner_id, None)
        if old_key is not None and self._key_to_owner.get(old_key) == owner_id:
            del self._key_to_owner[old_key]

    async def _load_or_create_private_key(self, scope: Scope) -> bytes:
        """读取本主人私钥；若保管库里还没有则生成一把并写入。"""
        vault = self._vault()
        tenant = str(scope.owner_id)
        try:
            encoded = await vault.get(tenant, PRIVATE_KEY_SECRET_NAME)
            return _decode_private_key(encoded)
        except SecretMissingError:
            raw = wire.generate_private_key()
            actor = f"{scope.actor.kind}:{scope.actor.id}"
            await vault.put(tenant, PRIVATE_KEY_SECRET_NAME, _encode_private_key(raw), actor=actor)
            return raw

    async def ensure_identity(self, scope: Scope) -> PeerNode:
        """取本主人的公开互联身份；还没有则生成 Ed25519 密钥对并持久化（幂等）。"""
        storage = self._storage()
        existing = await storage.documents.get(scope, COLL_IDENTITY, IDENTITY_DOC_ID)
        if existing is not None:
            peer = wire.peer_from_wire(existing.body)
            self._remember(peer)
            return peer
        async with self._lock_for(scope.owner_id):
            existing = await storage.documents.get(scope, COLL_IDENTITY, IDENTITY_DOC_ID)
            if existing is not None:
                peer = wire.peer_from_wire(existing.body)
                self._remember(peer)
                return peer
            raw = await self._load_or_create_private_key(scope)
            public_key = wire.public_key_of(raw)
            profile = await self._profiles().profile(scope)
            peer = PeerNode(
                owner_id=scope.owner_id,
                kind=profile.kind,
                display_name=profile.display_name,
                public_key=public_key,
                endpoint=self._endpoint_for(scope.owner_id),
            )
            event = IdentityCreated(owner_id=str(scope.owner_id), public_key=public_key)
            try:
                async with storage.unit_of_work(scope) as uow:
                    await uow.documents.put(
                        scope,
                        COLL_IDENTITY,
                        IDENTITY_DOC_ID,
                        wire.peer_to_wire(peer),
                        label=SYSTEM_LABEL,
                        expected_version=None,
                    )
                    uow.events.append(
                        "federation.IdentityCreated",
                        event.model_dump(mode="json"),
                        label=SYSTEM_LABEL,
                    )
            except VersionConflict:
                # 并发进程抢先写入：重读已落库的权威身份
                doc = await storage.documents.get(scope, COLL_IDENTITY, IDENTITY_DOC_ID)
                if doc is None:
                    raise
                peer = wire.peer_from_wire(doc.body)
            self._remember(peer)
            return peer

    async def sign(self, scope: Scope, data: bytes) -> str:
        """用本主人的 Ed25519 私钥签名；尚未生成身份时先自动建身份。"""
        await self.ensure_identity(scope)
        encoded = await self._vault().get(str(scope.owner_id), PRIVATE_KEY_SECRET_NAME)
        return wire.sign_bytes(_decode_private_key(encoded), data)

    def verify(self, public_key: str, data: bytes, signature: str) -> bool:
        """用公钥验签，复用冻结的 ``wire.verify_signature``。"""
        return wire.verify_signature(public_key, data, signature)

    async def get_public_identity(self, owner_id: OwnerId) -> PeerNode | None:
        """按 ``owner_id`` 只读查询已建好的公开 ``PeerNode``；不触发密钥生成。"""
        try:
            sys_scope = await self._issuer().system(owner_id, actor_id="federation.public")
        except OwnerInactive:
            self.evict_owner(owner_id)
            return None
        doc = await self._storage().documents.get(sys_scope, COLL_IDENTITY, IDENTITY_DOC_ID)
        if doc is None:
            return None
        peer = wire.peer_from_wire(doc.body)
        self._remember(peer)
        return peer

    async def find_owner_by_public_key(self, public_key: str) -> OwnerId | None:
        """按收件公钥定位本机 ``OwnerId``；未命中缓存时逐主人经系统作用域扫描回填。"""
        cached = self._key_to_owner.get(public_key)
        if cached is not None:
            return cached
        storage = self._storage()
        issuer = self._issuer()
        async for owner_id in storage.owners():
            if owner_id in self._owner_to_key:
                continue
            try:
                sys_scope = await issuer.system(owner_id, actor_id="federation.router")
            except OwnerInactive:
                continue
            doc = await storage.documents.get(sys_scope, COLL_IDENTITY, IDENTITY_DOC_ID)
            if doc is None:
                continue
            peer = wire.peer_from_wire(doc.body)
            self._remember(peer)
            if peer.public_key == public_key:
                return owner_id
        return self._key_to_owner.get(public_key)


__all__ = ["VaultFederationIdentity"]
