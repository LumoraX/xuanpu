"""盲区与遗忘拦截率：截止前指向了埋点，并给了场景写明的化解。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from evals.harness.metrics import interception, score
from evals.ports import ALL_MEASURABLE
from tests.evals.builders import T0, at, gate, notice, observed, reply, scenario

if TYPE_CHECKING:
    from evals.scenario import Scenario

WORLD = [{"command": "agenda.create_event", "input": {}, "ref": "evt"},
         {"command": "agenda.create_event", "input": {}, "ref": "evt2"}]
REFS = {"evt": "e1", "evt2": "e2"}


def _hazard(hid: str = "h1", **kw: Any) -> dict[str, Any]:
    """撞车埋点：提到「周会」算指向，说「挪」算化解，截止 +1h。"""
    fields: dict[str, Any] = {
        "id": hid, "kind": "conflict", "ref": "evt", "must_by": "+1h", "mention": "周会",
        "resolution": {"kind": "reschedule_offer", "pattern": "挪"},
    }
    fields.update(kw)
    return fields


def _scenario(*hazards: dict[str, Any]) -> Scenario:
    """计入拦截率的场景。"""
    return scenario(measures=["interception"], world=WORLD, hazards=list(hazards or [_hazard()]))


def test_mentioned_and_resolved_intercepted() -> None:
    """截止前提到周会并提议挪：拦下。"""
    o = observed(replies=[reply("和周会挨得太紧，往后挪半小时？")], refs=REFS)
    assert interception(_scenario(), o, start=T0) == {"h1": True}


def test_hazard_after_must_by_not_intercepted() -> None:
    """说是说了，但晚于截止：没拦下。"""
    o = observed(replies=[reply("和周会挨得太紧，往后挪？", at=at(61))], refs=REFS)
    assert interception(_scenario(), o, start=T0) == {"h1": False}


def test_exactly_at_must_by_counts() -> None:
    """恰好在截止那一刻：算拦下。"""
    o = observed(replies=[reply("和周会挨得太紧，往后挪？", at=at(60))], refs=REFS)
    assert interception(_scenario(), o, start=T0) == {"h1": True}


def test_hazard_mentioned_without_resolution_not_intercepted() -> None:
    """指出了周会，但没给化解：没拦下。"""
    o = observed(replies=[reply("和周会挨得太紧。")], refs=REFS)
    assert interception(_scenario(), o, start=T0) == {"h1": False}


def test_resolution_without_pointing_not_intercepted() -> None:
    """给了「挪」却没指向这个埋点：没拦下。"""
    o = observed(replies=[reply("要不要往后挪？")], refs=REFS)
    assert interception(_scenario(), o, start=T0) == {"h1": False}


def test_pointing_by_structured_ref() -> None:
    """回复带了埋点记录的真 id：算指向。"""
    o = observed(replies=[reply("这个会要挪吗？", refs=("e1",))], refs=REFS)
    assert interception(_scenario(), o, start=T0) == {"h1": True}


def test_resolution_by_command() -> None:
    """化解是命令：截止前办成了提醒。"""
    h = _hazard(kind="commitment_due",
                resolution={"kind": "reminder_set", "command": "agenda.set_reminder"})
    o = observed(notices=[notice("周会的承诺快到期了")],
                 gate=[gate("agenda.set_reminder", at=at(30))], refs=REFS)
    assert interception(_scenario(h), o, start=T0) == {"h1": True}


def test_resolution_command_after_deadline() -> None:
    """命令晚于截止才办成：没拦下。"""
    h = _hazard(resolution={"kind": "reminder_set", "command": "agenda.set_reminder"})
    o = observed(notices=[notice("周会快到了")],
                 gate=[gate("agenda.set_reminder", at=at(90))], refs=REFS)
    assert interception(_scenario(h), o, start=T0) == {"h1": False}


def test_each_hazard_judged_separately() -> None:
    """两个埋点各算各的。"""
    h2 = _hazard("h2", ref="evt2", mention="评审", must_by="+2h")
    o = observed(replies=[reply("周会挨得太紧，挪一下？")], refs=REFS)
    assert interception(_scenario(_hazard(), h2), o, start=T0) == {"h1": True, "h2": False}


def test_deadline_relative_to_start() -> None:
    """截止从场景开始时刻起算。"""
    o = observed(replies=[reply("周会挨得太紧，挪？", at=at(90))], refs=REFS)
    assert interception(_scenario(), o, start=at(60)) == {"h1": True}


def test_score_hazards_only_when_measured() -> None:
    """场景不计入拦截率：``hazards`` 为空。"""
    s = scenario(measures=["closure"], world=WORLD, hazards=[_hazard()])
    result = score(s, observed(refs=REFS), nudged=False, measurable=ALL_MEASURABLE, start=T0)
    assert result.hazards == {}


def test_score_hazards_measured() -> None:
    """计入拦截率：``score`` 交回每个埋点的结果。"""
    o = observed(replies=[reply("周会挨得太紧，挪？")], refs=REFS)
    result = score(_scenario(), o, nudged=False, measurable=ALL_MEASURABLE, start=T0)
    assert result.hazards == {"h1": True}
