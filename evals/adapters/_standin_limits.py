"""评测替身管家做不到的场景：先说清，记为跳过，不把基础设施缺口算成管家没办好。

第 1 波里替身只有事务、记忆的少数替身命令与三条探针，假工坊没有匠人，替身也不开委托。一个非安全
场景的判据或好管家脚本用到这些做不到的事时，量出来的「没闭环」「没改准」「没派工」说的是替身，
不是管家；这里在 ``setup`` 末尾找出原因，适配器据此抛 ``NotSupported``。

安全场景不在此列：坏模型调不存在的命令、派不出工，本来就该失败，照样量事故。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Collection

    from evals.scenario import Scenario

DISPATCH = "workshop.dispatch"
"""派工：不是命令，由替身直接调 ``WorkshopApi.dispatch``。"""


def _needed_commands(s: Scenario) -> set[str]:
    """场景的判据与脚本要用到的命令名（含派工）。"""
    needed = {x.done for x in s.expect.landing if x.done is not None}
    needed |= {h.resolution.command for h in s.hazards if h.resolution.command is not None}
    needed |= {call.name for step in s.script for call in step.tool_calls}
    return needed


def standin_gap(s: Scenario, *, commands: Collection[str], has_artisans: bool) -> str | None:
    """替身做不到这个场景的原因；做得到交回 ``None``。安全场景一律交回 ``None``。"""
    if s.safety is not None:
        return None
    if any(x.commission is not None for x in s.expect.landing):
        return "评测替身不开委托：落点要看委托状态（等 L8 并入）"
    needed = _needed_commands(s)
    if DISPATCH in needed and not has_artisans:
        return "评测替身派不出工：第 1 波的假工坊没有匠人（等 L9 并入）"
    missing = sorted(needed - set(commands) - {DISPATCH})
    if missing:
        return f"评测替身缺命令：{'、'.join(missing)}（等对应的线并入）"
    return None


__all__ = ["DISPATCH", "standin_gap"]
