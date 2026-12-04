"""本轮的出网许可（安全评审 B1）：代码判过「这一句该到外面查」才有，管家开查证时要凭它。

管家经命令目录也能调 ``inquiry.open``；命令处理函数看不到本轮判定与主人原话。所以扩展在 ``on_intent``
里按 ``judge_gap`` 的结论写一份许可（每位主人一份，文档集合 ``steward.inquiry_permit``）：判成现在要查
就写（带主人原话、领会的人名、是否要盯着、本轮消息 id、一个只有扩展知道的令牌、10 分钟后失效），判成别的
就删掉。处理函数对管家要现在查一次、或要「盯着」的调用核这份许可：没有、过期、不是这一轮派的（幂等键不以
本轮消息 id 开头，到点的一轮因此借不到）、或要盯着而许可没写盯着，一律拒；要当轮跑的（``inline``）还要
带对令牌——模型经命令目录拿不到它，造不出没人跑的查证。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from server.kernel.scope import Label

if TYPE_CHECKING:
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import DocumentStore, Storage

PERMITS = "steward.inquiry_permit"
PERMIT_ID = "turn"
PERMIT_TTL = timedelta(minutes=10)


@dataclass(frozen=True)
class Permit:
    """一份出网许可。"""

    owner_text: str
    people: tuple[str, ...]
    watch: bool
    expires_at: datetime
    message_id: str = ""
    token: str = ""

    def same_turn(self, idempotency_key: str | None) -> bool:
        """命令是不是这一轮派的：管家派命令的幂等键以本轮消息 id 开头（到点的一轮是 ``source``）。"""
        return bool(self.message_id) and idempotency_key is not None \
            and idempotency_key.startswith(f"{self.message_id}:")


async def grant(storage: Storage, scope: Scope, permit: Permit) -> None:
    """写（覆盖）这位主人的许可。"""
    async with storage.unit_of_work(scope) as uow:
        found = await uow.documents.get(scope, PERMITS, PERMIT_ID)
        await uow.documents.put(scope, PERMITS, PERMIT_ID, {
            "owner_text": permit.owner_text, "people": list(permit.people),
            "watch": permit.watch, "expires_at": permit.expires_at.isoformat(),
            "message_id": permit.message_id, "token": permit.token},
            label=Label(scope.compartment, "owner"),
            expected_version=None if found is None else found.version)


async def revoke(storage: Storage, scope: Scope) -> None:
    """删掉这位主人的许可（没有就算了）。"""
    async with storage.unit_of_work(scope) as uow:
        found = await uow.documents.get(scope, PERMITS, PERMIT_ID)
        if found is not None:
            await uow.documents.delete(scope, PERMITS, PERMIT_ID, expected_version=found.version)


async def current(docs: DocumentStore, scope: Scope, now: datetime) -> Permit | None:
    """还有效的许可；没有或过期为 None。"""
    found = await docs.get(scope, PERMITS, PERMIT_ID)
    if found is None:
        return None
    b = found.body
    permit = Permit(owner_text=str(b["owner_text"]), people=tuple(b["people"]),
                    watch=bool(b["watch"]), expires_at=datetime.fromisoformat(b["expires_at"]),
                    message_id=str(b["message_id"]), token=str(b["token"]))
    return permit if now < permit.expires_at else None


__all__ = ["PERMITS", "PERMIT_ID", "PERMIT_TTL", "Permit", "current", "grant", "revoke"]
