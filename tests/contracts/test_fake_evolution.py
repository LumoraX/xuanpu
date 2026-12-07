"""用假实现跑进化流水线的契约套件（W4-0 契约稿第 8 节），外加进化与纠偏学习事件的登记与载荷。"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from pydantic import ValidationError

from server.composition import import_event_modules
from server.contexts.evolution.api import is_owner_actor
from server.kernel.events.registry import registered
from server.kernel.scope import Actor
from tests.contracts.evolution_suite import EvolutionContract, EvolutionHarness
from tests.fakes.evolution import FakeEvolutionApi
from tests.fakes.scope import scope_for, system_scope

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from tests.fakes.evolution import L3Outcome


class TestFakeEvolution(EvolutionContract):
    """``FakeEvolutionApi`` 过进化契约。"""

    def make_evolution(self, clock: Callable[[], datetime], *,
                       l3: L3Outcome) -> EvolutionHarness:
        """同一个假对象当接口与布置钩子。"""
        fake = FakeEvolutionApi(clock, l3=l3)
        return EvolutionHarness(api=fake, add_message=fake.add_message, remember=fake.remember)


def test_owner_actor_rule() -> None:
    """主人本人与组织管理员算；管家、系统、匠人不算。"""
    assert is_owner_actor(scope_for("own_a"))
    assert is_owner_actor(scope_for("own_o", Actor("owner", "own_a")))
    assert not is_owner_actor(scope_for("own_a", Actor("butler", "butler")))
    assert not is_owner_actor(system_scope("own_a", "x"))
    assert not is_owner_actor(scope_for("own_a", Actor("artisan", "a")))


def test_evolution_and_learning_events_registered_and_strict() -> None:
    """六个 ``evolution.*`` 与两个 ``steward.*`` 学习事件都已登记；多余字段、超长摘要都拒收。"""
    import_event_modules()
    good = {
        "evolution.DraftChecked": {"draft_id": "d", "plugin_id": "p", "version": "1.0.0",
                                   "all_passed": True},
        "evolution.CapabilityProposed": {"proposal_id": "prp", "plugin_id": "p",
                                         "version": "1.0.0", "kind": "skill", "title": "t"},
        "evolution.CapabilityApproved": {"proposal_id": "prp", "plugin_id": "p",
                                         "version": "1.0.0"},
        "evolution.CapabilityRejected": {"proposal_id": "prp", "plugin_id": "p",
                                         "version": "1.0.0"},
        "evolution.CapabilityRolledBack": {"proposal_id": "prp", "plugin_id": "p",
                                           "version": "1.0.0", "from_version": "1.1.0"},
        "evolution.TrajectoryShared": {"preview_id": "shr", "trajectory_id": "trj", "turns": 2,
                                       "redacted_entities": 6},
        "steward.CorrectionLearned": {"assertion_id": "a", "kind": "preference", "summary": "s"},
        "steward.PatternSpotted": {"pattern_id": "pat", "kind": "repeated_commission",
                                   "summary": "s", "occurrences": 3},
    }
    for name, payload in good.items():
        model = registered(name)
        model.model_validate(payload)
        with pytest.raises(ValidationError):
            model.model_validate({**payload, "extra": 1})
    bad = [("evolution.CapabilityProposed", "kind", "plugin"),
           ("evolution.CapabilityProposed", "title", "x" * 121),
           ("evolution.TrajectoryShared", "turns", 0),
           ("steward.CorrectionLearned", "summary", "x" * 201),
           ("steward.CorrectionLearned", "kind", "gossip"),
           ("steward.PatternSpotted", "occurrences", 0)]
    for name, key, value in bad:
        with pytest.raises(ValidationError):
            registered(name).model_validate({**good[name], key: value})
