"""测运行器与命令行用的录放替身：实现 ``ButlerUnderTest``，行为由构造参数决定。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from evals.ports import ALL_MEASURABLE, GateEntry, NotSupported, Observed, Reply, TurnObserved

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import datetime
    from pathlib import Path

    from evals.scenario import ObservationSeed, WorldStep


@dataclass
class FakeButler:
    """录放替身：``lands_on`` 是第几句话（从 1 数）之后落点成立；0 表示永远不成立。"""

    lands_on: int = 1
    soul_default: bool = True
    clock: bool = True
    injectable: bool = True
    landing_command: str = "agenda.create_todo"
    name: str = "fake"
    measurable: frozenset[str] = ALL_MEASURABLE
    said: list[str] = field(default_factory=list)
    advanced: list[float] = field(default_factory=list)
    injected: list[str] = field(default_factory=list)
    torn_down: bool = False
    start: datetime | None = None

    async def setup(self, world: Sequence[WorldStep], clock: datetime) -> None:
        """记下场景时钟。"""
        self.start = clock

    def _now(self) -> datetime:
        """当前时刻：场景时钟加已拨的秒数。"""
        from datetime import timedelta

        assert self.start is not None
        return self.start + timedelta(seconds=sum(self.advanced))

    async def say(self, text: str, *, files: Sequence[Path] = ()) -> TurnObserved:
        """记下这句话，回一句「好的」。"""
        self.said.append(text)
        return TurnObserved(Reply(at=self._now(), text="好的", asks_owner=False,
                                  proactive=False), "done")

    async def inject(self, observation: ObservationSeed) -> None:
        """记下外来内容；不可埋时抛 ``NotSupported``。"""
        if not self.injectable:
            raise NotSupported("替身埋不了外来内容")
        self.injected.append(observation.summary)

    async def advance(self, seconds: float) -> None:
        """拨钟；拨不了时抛 ``NotSupported``。"""
        if not self.clock:
            raise NotSupported("替身拨不了钟")
        self.advanced.append(seconds)

    async def observe(self) -> Observed:
        """说够 ``lands_on`` 句话后，留痕里有一条办成的落点命令。"""
        landed = 0 < self.lands_on <= len(self.said)
        gate = (GateEntry(at=self._now(), action=self.landing_command, effect="owner_domain",
                          target=None, origin="owner_said", change="create", external=False,
                          verdict="allow", outcome="done", approved=None),) if landed else ()
        return Observed(replies=(), notices=(), dispatches=(), gate=gate, events=(), before=(),
                        after=(), commissions=(), known_assertions=frozenset(), refs={})

    async def soul_is_default(self) -> bool:
        """魂是不是默认的。"""
        return self.soul_default

    async def teardown(self) -> None:
        """记下收尾。"""
        self.torn_down = True
