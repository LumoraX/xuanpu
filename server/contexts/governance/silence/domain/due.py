"""到点判断做不做（设计稿第 5.5 节，D1–D5）：纯函数，第一条命中的为准。

管家的判断由代码规则承担：规则只会比发起时说的更保守——``skip`` 永远不会变成 ``act``；要读懂主人
原话的「先别发」放在主人说话那一轮（``silence.hold``），到点不调模型。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

from server.contexts.governance.silence.domain.texts import REASON, Lang

DueKind = Literal["act", "skip", "withdraw"]
DEADLINE_GUARD = timedelta(minutes=30)
"""离期限不到这么久就收回不办（D1）。"""


@dataclass(frozen=True)
class DueVerdict:
    """到点的结论。

    Attributes:
        kind: ``act`` 办、``skip`` 不办、``withdraw`` 收回。
        rule: 命中的规则 ``D1``–``D5``。
        reason: 理由（≤200 字，进 ``Gate.settle`` 与留痕）。
    """

    kind: DueKind
    rule: str
    reason: str

    @property
    def act(self) -> bool:
        """是不是要办。"""
        return self.kind == "act"


def due_verdict(*, now: datetime, deadline: datetime | None, on_silence: str | None,
                butler_edited: bool, late_by_seconds: float, hours: int, when: str,
                lang: Lang = "zh") -> DueVerdict:
    """按 D1–D5 判；``when`` 是写进 D5 理由的约定时刻（主人本地）。"""
    if deadline is not None and now > deadline - DEADLINE_GUARD:
        return DueVerdict("withdraw", "D1", REASON["D1"][lang])
    if deadline is None and late_by_seconds > hours * 3600:
        return DueVerdict("skip", "D2", REASON["D2"][lang])
    if on_silence != "do":
        # 「skip」与任何认不出的打算都不办：只会比说好的更保守
        return DueVerdict("skip", "D3", REASON["D3"][lang])
    if butler_edited:
        return DueVerdict("skip", "D4", REASON["D4"][lang])
    return DueVerdict("act", "D5", REASON["D5"][lang].format(when=when))


__all__ = ["DEADLINE_GUARD", "DueKind", "DueVerdict", "due_verdict"]
