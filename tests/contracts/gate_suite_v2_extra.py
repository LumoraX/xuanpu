"""第二版闸门契约的补充用例（``gate_suite.py`` 已近 800 行，新用例放这里）。

``GateV2ExtraContract`` 继承 ``GateV2Contract``，只写不跑（类名不以 ``Test`` 开头）；真假闸门的运行文件
改为继承它，钩子不变。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from server.kernel.gate.ports import EffectClass
from tests.contracts.gate_suite import BUTLER_A, A, GateV2Contract, oc

if TYPE_CHECKING:
    from server.kernel.gate.seal import SealKey

__all__ = ["GateV2ExtraContract"]


class GateV2ExtraContract(GateV2Contract):
    """第二版闸门契约（补充）：重复记「结果不明」。"""

    async def test_repeat_unknown_after_approved_confirm_is_noop(
            self, seal_key: SealKey) -> None:
        """主人批准的 confirm 记了 ``unknown``（拍板被清、不再放行）后再记一次 ``unknown``：空操作。

        重启恢复（``DeferredRunner.recover``）会对「判定已记、暂存还没终了」的再记一次 ``unknown``，
        这里不能抛「没放行」。别的结果照旧：没放行抛 ``ValueError``。
        """
        gate = self.gate_with(seal_key)
        decision = await gate.decide(oc())
        assert decision.verdict == "confirm"
        await gate.resolve(A, decision.decision_id, approved=True)
        await gate.record(BUTLER_A, decision.decision_id, outcome="unknown", receipt_ref=None)
        await gate.record(BUTLER_A, decision.decision_id, outcome="unknown", receipt_ref=None)
        view = await self.view(gate, A, decision.decision_id)
        assert (view.waiting, view.resolution) == (True, None)
        with pytest.raises(ValueError, match="没放行"):
            await gate.record(BUTLER_A, decision.decision_id, outcome="done", receipt_ref=None)

    async def test_repeat_unknown_after_allow_is_noop(self, seal_key: SealKey) -> None:
        """直接放行的记了 ``unknown`` 后再记 ``unknown``：空操作，R0 仍拦同一幂等键。"""
        gate = self.gate_with(seal_key)
        request = oc(EffectClass.OWNER_DOMAIN, target=None, facts=None, key="k1")
        first = await gate.decide(request)
        assert first.verdict == "allow"
        await gate.record(BUTLER_A, first.decision_id, outcome="unknown", receipt_ref=None)
        await gate.record(BUTLER_A, first.decision_id, outcome="unknown", receipt_ref=None)
        assert (await gate.decide(request)).verdict == "deny"

