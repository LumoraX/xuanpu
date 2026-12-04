"""「这种事别问我」按代码分成两种理解（设计稿第 5.5 节）：纯函数，不看模型怎么说。

分流只看每个动作在命令登记表里的效应：

1. 有动钱（``MONEY``）或审批（``APPROVAL``）的 → ``refuse``：什么都不建，钱和审批不能长期授权；
2. 有不认识的命令 → ``unknown``；
3. 全是主人地盘（``OWNER_DOMAIN``）→ 只有偏好；全是对外、承诺 → 只有授权；
4. 两类混着 → 拆开：主人地盘的部分记偏好，对外的部分出卡。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from server.kernel.gate.ports import EffectClass

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

_FORBIDDEN = frozenset({EffectClass.MONEY, EffectClass.APPROVAL})
_GRANTABLE = frozenset({EffectClass.OUTWARD, EffectClass.COMMITMENT})


@dataclass(frozen=True)
class Reading:
    """一次分流的结果。

    Attributes:
        verdict: ``refuse``（钱、审批）、``unknown``（不认识的命令）、``split``（按两部分办）。
        preference: 记成偏好的动作（主人地盘里的）。
        grant: 出授权卡的动作（对外、承诺）。
        unknown: 不认识的命令名。
    """

    verdict: Literal["refuse", "unknown", "split"]
    preference: tuple[str, ...] = ()
    grant: tuple[str, ...] = ()
    unknown: tuple[str, ...] = ()


def classify(actions: Sequence[str], effect_of: Callable[[str], EffectClass | None]) -> Reading:
    """按效应把动作分到偏好、授权两部分；钱与审批整件拒，不认识的整件不办。"""
    effects = {name: effect_of(name) for name in actions}
    if any(e in _FORBIDDEN for e in effects.values()):
        return Reading("refuse")
    unknown = tuple(n for n, e in effects.items()
                    if e is None or (e not in _GRANTABLE and e != EffectClass.OWNER_DOMAIN))
    if unknown:
        return Reading("unknown", unknown=unknown)
    return Reading(
        "split",
        preference=tuple(n for n, e in effects.items() if e == EffectClass.OWNER_DOMAIN),
        grant=tuple(n for n, e in effects.items() if e in _GRANTABLE))


def family(command: str) -> str:
    """命令所属的族（``agenda.create_todo`` → ``agenda``），偏好按族记。"""
    return command.split(".", 1)[0]


__all__ = ["Reading", "classify", "family"]
