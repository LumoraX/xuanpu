"""记忆的事件处理器：忘掉之后清掉还留着旧值的撤回快照（设计稿 5.4）。

``memory.AssertionForgotten`` 提交之后，``DiscardForgotten`` 按载荷里的 ``undo_ids`` 逐个调
``UndoRegistry.discard``：那些句柄的反向命令里可能带着被忘掉的旧值（改正前的修订号、实体的旧名字），
忘掉之后不能再留。至少一次、幂等：已经没有的句柄 ``discard`` 返回 False，也算处理过。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from server.contexts.memory.events import AssertionForgotten

if TYPE_CHECKING:
    from server.contexts.memory.application import Provider
    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.gate.ports import UndoRegistry
    from server.kernel.scope import ScopeIssuer

__all__ = ["DISCARD_ACTOR", "DiscardForgotten"]

DISCARD_ACTOR = "memory.discard_undo"
"""处理器名，也是它签发系统作用域时的执行者 id。"""


class DiscardForgotten:
    """处理 ``memory.AssertionForgotten``：丢弃事件里列出的每个撤回句柄。"""

    def __init__(self, *, undo: Provider[UndoRegistry], issuer: Provider[ScopeIssuer]) -> None:
        """注入撤回登记处与作用域签发器（都延迟取）。"""
        self._undo = undo
        self._issuer = issuer

    async def __call__(self, envelope: EventEnvelope) -> None:
        """逐个丢弃句柄；载荷不合 ``AssertionForgotten`` 抛 ``ValidationError``（不悄悄跳过）。

        主人不是 active 时签发作用域抛 ``OwnerInactive``，不吞掉：事件留着，之后会重投。
        """
        event = AssertionForgotten.model_validate(envelope.payload)
        if not event.undo_ids:
            return
        scope = await self._issuer().system(envelope.owner_id, actor_id=DISCARD_ACTOR)
        undo = self._undo()
        for undo_id in event.undo_ids:
            # 返回 False 表示已经用掉、过期清掉或丢弃过：要的结果已经达成
            await undo.discard(scope, undo_id)
