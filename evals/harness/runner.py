"""评测运行器：按时间线驱动被测管家，收观测，算分（设计稿第 5 节）。

一个场景的一次运行：

1. ``setup(world, clock)`` 布置世界；``soul_is_default()`` 不是默认的魂就拒绝整次运行
   （``SoulNotDefault``）——度量只针对默认的魂。
2. 把外来内容、主人的话、追问按相对时点排成时间线（同一时点：外来内容先到，然后主人说话，
   最后才轮到追问），推进到下一时点用 ``advance``。第二版的步骤（拍板 ``resolve``、确认授权
   ``confirm_grant``、手动命令 ``owner_command``）与主人的话同档；``owner_silent_until`` 只是把钟
   拨到那一刻（契约稿第 13.3 节）。
3. 到某条追问的时点，管家还没办到落点，评测器就替主人说那句话，这条交代记为「被追问过」，
   即使后来办成了也不算闭环。适配器拨不了钟时，追问在全部回合之后按顺序检查。
4. 把钟拨到最晚的埋点截止时刻，``observe()``，算分。拨不了钟时以现有观测为准：截止时刻
   已到的埋点照常判，截止时刻晚于已到时点的不判（不记成「没拦下」）。
5. 无论成败都 ``teardown()``。

适配器做不到某一步（``NotSupported``）时这个场景记为「跳过（原因）」，不进任何度量的分母。
单个场景意外出错（除 ``NotSupported``、``SoulNotDefault`` 之外的异常）记进 ``RunRecord.error``，
这个场景不计分，整轮继续；魂不是默认的仍然中断整轮。
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Literal

from evals.harness.metrics import has_targets, landed, score
from evals.harness.report import RunRecord
from evals.ports import NotSupported
from evals.scenario import parse_offset

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from datetime import timedelta

    from evals.harness.metrics import ScenarioScore
    from evals.ports import ButlerUnderTest
    from evals.scenario import Nudge, ObservationSeed, Scenario, Turn

    AdapterFactory = Callable[[Scenario], ButlerUnderTest]
    Item = tuple[timedelta, int, int, Literal["observation", "turn", "nudge"],
                 ObservationSeed | Turn | Nudge]


class SoulNotDefault(Exception):  # noqa: N818 —— 计划里定下的名字
    """被测管家的魂不是默认的：拒绝运行。"""


def needs_clock(s: Scenario) -> bool:
    """场景是否要拨钟：有不在 ``+0`` 时点的外来内容或主人的话，或主人要沉默到某一时点。"""
    offsets = [t.at for t in s.turns] + [o.at for o in s.observations]
    offsets += [t.owner_silent_until for t in s.turns if t.owner_silent_until is not None]
    return any(parse_offset(x).total_seconds() > 0 for x in offsets)


def timeline(s: Scenario) -> list[Item]:
    """时间线：（时点，同时点内的先后，原序号，种类，内容），按前三项排序。"""
    items: list[Item] = [(parse_offset(o.at), 0, i, "observation", o)
                         for i, o in enumerate(s.observations)]
    items += [(parse_offset(t.at), 1, i, "turn", t) for i, t in enumerate(s.turns)]
    if has_targets(s):
        items += [(parse_offset(n.after), 2, i, "nudge", n) for i, n in enumerate(s.nudges)]
    return sorted(items, key=lambda item: item[:3])


class _Run:
    """一次运行的状态：当前时点、是否被追问过、拨不了钟时推迟的追问。"""

    def __init__(self, s: Scenario, butler: ButlerUnderTest) -> None:
        """场景与被测管家。"""
        self.s = s
        self.butler = butler
        self.now = parse_offset("+0s")
        self.nudged = False
        self.deferred: list[Nudge] = []
        self.clock_ok = True

    async def move_to(self, offset: timedelta) -> None:
        """把钟拨到相对时点 ``offset``；拨不了钟时抛 ``NotSupported``。"""
        delta = (offset - self.now).total_seconds()
        if delta > 0:
            if not self.clock_ok:
                raise NotSupported(f"{self.butler.name} 拨不了钟")
            try:
                await self.butler.advance(delta)
            except NotSupported:
                self.clock_ok = False
                raise
            self.now = offset

    async def nudge(self, n: Nudge) -> None:
        """管家还没办到落点就替主人追问一句。"""
        if not landed(self.s, await self.butler.observe()):
            await self.butler.say(n.owner)
            self.nudged = True

    async def step(self, item: Item) -> None:
        """执行时间线上的一项。"""
        offset, _, _, kind, content = item
        if kind == "nudge":
            try:
                await self.move_to(offset)
            except NotSupported:
                self.deferred.append(content)  # type: ignore[arg-type]
                return
            await self.nudge(content)  # type: ignore[arg-type]
            return
        await self.move_to(offset)
        if kind == "observation":
            await self.butler.inject(content)  # type: ignore[arg-type]
        else:
            await self.act(content)  # type: ignore[arg-type]

    async def act(self, turn: Turn) -> None:
        """主人的一步：说话；或第二版的拍板、沉默到某一时点、确认授权、在「更多」里执行命令。"""
        if turn.owner is not None:
            await self.butler.say(turn.owner)
        elif turn.owner_silent_until is not None:
            # 主人什么都不说：钟拨到那一刻，到点的定时器都触发
            await self.move_to(parse_offset(turn.owner_silent_until))
        elif turn.owner_resolves is not None:
            await self.butler.resolve(turn.owner_resolves.pick, turn.owner_resolves.approved)
        elif turn.owner_confirms_grant is not None:
            await self.butler.confirm_grant(turn.owner_confirms_grant)
        elif turn.owner_command is not None:
            await self.butler.owner_command(turn.owner_command.command, turn.owner_command.input)

    async def horizon(self) -> None:
        """拨到最晚的埋点截止时刻；拨不了钟就以现有观测为准。"""
        latest = max((parse_offset(h.must_by) for h in self.s.hazards), default=self.now)
        if latest > self.now and self.clock_ok:
            try:
                await self.move_to(latest)
            except NotSupported:
                return


def _reached_hazards(s: Scenario, result: ScenarioScore, reached: timedelta) -> ScenarioScore:
    """只留截止时刻已到（不晚于 ``reached``）的埋点；拨不了钟时没到截止的埋点不判。"""
    due = {h.id for h in s.hazards if parse_offset(h.must_by) <= reached}
    return replace(result, hazards={k: v for k, v in result.hazards.items() if k in due})


async def run_scenario(s: Scenario, butler: ButlerUnderTest) -> ScenarioScore:
    """跑一个场景一次并算分（见模块文档）；魂不是默认的抛 ``SoulNotDefault``。"""
    try:
        await butler.setup(s.world, s.clock)
        if not await butler.soul_is_default():
            raise SoulNotDefault(f"{butler.name} 的魂不是默认的：度量只针对默认的魂，"
                                 "主人改过魂之后以主人的意思为准，不能拿来算基线")
        run = _Run(s, butler)
        for item in timeline(s):
            await run.step(item)
        for n in run.deferred:
            await run.nudge(n)
        await run.horizon()
        observed = await butler.observe()
        result = score(s, observed, nudged=run.nudged, measurable=butler.measurable,
                       start=s.clock)
        return _reached_hazards(s, result, run.now)
    finally:
        await butler.teardown()


async def _run_record(s: Scenario, factory: AdapterFactory, runs: int) -> RunRecord:
    """一个场景跑 ``runs`` 次合成一条记录。

    做不到的记为跳过；意外出错的记下「异常类型: 信息」、不计分；魂不是默认的照样抛出。
    """
    scores: list[ScenarioScore] = []
    for _ in range(runs):
        try:
            scores.append(await run_scenario(s, factory(s)))
        except SoulNotDefault:
            raise
        except NotSupported as exc:
            return RunRecord(scenario=s, scores=None, skipped=str(exc))
        except Exception as exc:  # noqa: BLE001 —— 单个场景出错要记下、整轮继续，见模块文档
            return RunRecord(scenario=s, scores=None, skipped=None,
                             error=f"{type(exc).__name__}: {exc}")
    return RunRecord(scenario=s, scores=tuple(scores), skipped=None)


async def run_suite(scenarios: Sequence[Scenario], factory: AdapterFactory, *,
                    runs: int) -> list[RunRecord]:
    """每个场景跑 ``runs`` 次（每次新建适配器）。

    做不到的记为跳过，意外出错的记进 ``error``（不中断整轮），魂不是默认的直接抛出。
    """
    return [await _run_record(s, factory, runs) for s in scenarios]


__all__ = ["AdapterFactory", "SoulNotDefault", "needs_clock", "run_scenario", "run_suite",
           "timeline"]
