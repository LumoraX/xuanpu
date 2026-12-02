"""真的作用域签发器：按主人目录核对主人是 ``active`` 才签发。

``erasure_scope`` 只给 ``export_runner`` 的注销流程用，**不在 ``ScopeIssuer`` 协议上**：
注销中的主人（``erasing``）不能再经正常签发拿到作用域，但清理数据要带作用域，所以单开一个口子，
并且要求主人必须正处于 ``erasing``。
"""

from __future__ import annotations

import logging
from collections import Counter
from typing import TYPE_CHECKING

from server.kernel.owner.deferred import Deferred, resolve
from server.kernel.scope import Actor, Compartment, OwnerId, OwnerInactive, Scope

if TYPE_CHECKING:
    from collections.abc import Mapping

    from server.kernel.owner.directory import OwnerDirectory

_log = logging.getLogger(__name__)

ERASURE_ACTOR_ID = "owner.erasure"
"""注销流程的执行者 id。"""


class DirectoryScopeIssuer:
    """``ScopeIssuer`` 的真实现：主人不存在或不是 ``active`` 一律抛 ``OwnerInactive``。"""

    def __init__(self, directory: Deferred[OwnerDirectory] | OwnerDirectory) -> None:
        """目录可以是组合根的 ``Deferred``（资源打开后才取得到）或现成的对象。"""
        self._directory = directory
        self._counts: Counter[str] = Counter()

    def _dir(self) -> OwnerDirectory:
        """取目录：``Deferred`` 就现取，否则原样。"""
        d = self._directory
        return resolve(d)

    async def _require_active(self, owner_id: OwnerId) -> None:
        """主人不存在或不是 active 就抛 ``OwnerInactive``。"""
        owner = await self._dir().get_owner(owner_id)
        if owner is None or owner.status != "active":
            raise OwnerInactive(f"主人 {owner_id} 不是 active")

    async def owner(self, owner_id: OwnerId) -> Scope:
        """签发主人本人在私人隔间的作用域。"""
        await self._require_active(owner_id)
        return Scope(owner_id, Compartment.private(), Actor("owner", owner_id))

    async def system(self, owner_id: OwnerId, *, actor_id: str) -> Scope:
        """签发系统作用域；按 ``actor_id`` 计数并记 DEBUG（不写内容）。

        Raises:
            ValueError: ``actor_id`` 为空。
        """
        if not actor_id:
            raise ValueError("系统作用域的 actor_id 不能为空")
        await self._require_active(owner_id)
        self._counts[actor_id] += 1
        _log.debug("签发系统作用域 actor=%s", actor_id)
        return Scope(owner_id, Compartment.private(), Actor("system", actor_id))

    def issued_counts(self) -> Mapping[str, int]:
        """各 ``actor_id`` 已签发系统作用域的次数（快照）。"""
        return dict(self._counts)


async def erasure_scope(directory: OwnerDirectory, owner_id: OwnerId) -> Scope:
    """注销流程的作用域：主人必须正处于 ``erasing``，否则抛 ``OwnerInactive``。"""
    owner = await directory.get_owner(owner_id)
    if owner is None or owner.status != "erasing":
        raise OwnerInactive(f"主人 {owner_id} 不在注销中")
    return Scope(owner_id, Compartment.private(), Actor("system", ERASURE_ACTOR_ID))
