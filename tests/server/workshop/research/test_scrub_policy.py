"""匠人搜索词的清洗依据（同 N4 ``PolicySource`` 的口径）：人、私事值、主人名字；取不全就抛。"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from server.contexts.workshop.adapters.scrub_policy import LIMIT, ScrubPolicySource
from server.contexts.workshop.adapters.web_tools import ScrubIncomplete
from tests.server.workshop.support import A


class Memory:
    """只答 ``entities``、``find`` 的记忆替身。"""

    def __init__(self, people: int = 1, facts: list[tuple[str, str]] | None = None) -> None:
        """人数与（谓词, 值）。"""
        self.people = people
        self.facts = facts or []

    async def entities(self, scope: Any, **kw: Any) -> list[Any]:
        """认识的人。"""
        return [SimpleNamespace(name=f"人{i}", aliases=("别名",)) for i in range(self.people)]

    async def find(self, scope: Any, **kw: Any) -> list[Any]:
        """断言。"""
        return [SimpleNamespace(predicate=p, value=v) for p, v in self.facts]


class Profiles:
    """主人资料替身。"""

    async def profile(self, scope: Any) -> Any:
        """主人叫王小明。"""
        return SimpleNamespace(display_name="王小明")


async def test_policy_collects_people_private_values_and_owner_name() -> None:
    """人名与别名、私事谓词的值（至少 2 个字）、主人名字都进依据；非私事的值不进。"""
    memory = Memory(facts=[("address.home", "望京西园"), ("contact.phone", "13800138000"),
                           ("works_at", "宁拓"), ("health", "x")])
    source = ScrubPolicySource(memory=lambda: memory, profiles=Profiles)  # type: ignore[arg-type,return-value]
    policy = await source(A, "交代")
    assert (policy.owner_text, list(policy.known_people), list(policy.owner_names)) == (
        "交代", ["人0", "别名"], ["王小明"])
    assert list(policy.private_values) == ["望京西园", "13800138000"]


@pytest.mark.parametrize("memory", [Memory(people=LIMIT), Memory(facts=[("x", "y")] * LIMIT)])
async def test_policy_incomplete_raises(memory: Memory) -> None:
    """人或断言多到一次取不全：抛 ScrubIncomplete（这次不搜）。"""
    source = ScrubPolicySource(memory=lambda: memory, profiles=Profiles)  # type: ignore[arg-type,return-value]
    with pytest.raises(ScrubIncomplete):
        await source(A, "交代")
