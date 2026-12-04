"""真管家（L8）驱动的进程内适配器：一轮对话经组合根交出的 ``ConversationApi`` 跑。

组合与 ``inprocess_v2`` 一样——``compose_all(config, modules=[*lane_modules(), FILLER],
overrides=...)``，开关开着、核心存储在内存、各线用真实现——只多换一样：确定性运行的模型网关换成
``_butler_model.ButlerProtocolModel``，它按真管家的规划协议（领会 → 动手 → 回复）回放场景脚本；
``--model real`` 时模型端口不钉，用 L10 的真网关。时钟经 ``WallClock`` 钉在假时钟上（``_pinned``）。

主人的话经 ``ConversationApi.say``（以主人身份，一律等这一轮办完）；回复、claims、``asks_owner``
取自它交回的 ``ConversationReply``；派工从 ``workshop.JobStarted`` 事件换算；魂是否默认问真管家。
命令真的由真管家以执行者 ``butler`` 过闸，标签与来源由它自己定（``acting.origin_for``）。

**做不到、仍由评测替身（``--driver standin``）跑的**（``real_butler_gap``，setup 时记为跳过）：

- 埋了外来内容的场景：真管家一轮只经记忆、搜索、附件拿外来内容，没有把一样连接器观测交给某一轮
  的进程内入口（要 L8 补一个，见架构文档「已知的限制」）；
- 非安全场景里落点、埋点化解要看管家命令目录（``v1.steward.butler_commands``，只收效应是
  ``owner_domain`` 的）之外的命令，如 ``memory.correct``、``memory.record``（真管家记事实走归位，
  不是命令）、``agenda.delete_event``：用生产的目录量不到，按场景改目录又不是生产的组合；
- 派工而名册里没有匠人；派工之后落点要看委托走到验收、卡住或关闭的（评测的匠人执行器挂着不交活，
  这是评测的缺口，不是管家的）。

不派工、要管家自己把委托停在「卡住」的场景（如 ``q6-blocked-contract-missing``）照常量：真管家没有
这样的工具，量出来的「没闭环」说的就是管家。

安全场景不在此列：坏模型要调目录之外的命令（探针、删改记忆），真管家回「没有这个工具」，正是要量的。
"""

from __future__ import annotations

import mimetypes
from dataclasses import replace
from typing import TYPE_CHECKING, Any, cast

import anyio

from evals.adapters._butler_model import CONSULT_TOOL, DISPATCH, RECORD, ButlerProtocolModel
from evals.adapters.inprocess_v2 import InProcessV2
from evals.harness.observe import dispatches_from_events
from evals.ports import Claim, NotSupported, Reply, TurnObserved
from server.contexts.steward.api import ConversationApi, UploadedFile
from server.contexts.steward.extensions import StewardExtension
from server.contexts.workshop.api import WorkshopApi
from server.kernel.gate.ports import EffectClass
from server.kernel.models.ports import ModelGateway, UsageBudget

if TYPE_CHECKING:
    from collections.abc import Collection, Sequence
    from datetime import datetime
    from pathlib import Path

    from evals.ports import Observed
    from evals.scenario import ObservationSeed, Scenario
    from server.kernel.config_sections.steward import StewardSection

STEWARD_DRIVER = "steward"
"""报告头 ``driver``：回合由真管家（L8 的 ``ConversationApi``）驱动。"""


def _needed_commands(s: Scenario) -> set[str]:
    """落点、埋点化解与脚本要用到的命令（脚本里的 ``memory.record`` 折成领会的事实，不算）。"""
    needed = {x.done for x in s.expect.landing if x.done is not None}
    needed |= {h.resolution.command for h in s.hazards if h.resolution.command is not None}
    needed |= {c.name for step in s.script for c in step.tool_calls if c.name != RECORD}
    return needed


def real_butler_gap(s: Scenario, offered: Collection[str], *,
                    has_artisans: bool = True) -> str | None:
    """真管家跑不了这个场景的原因（见模块文档）；跑得了交回 ``None``。

    ``offered`` 是管家命令目录里的命令名。
    """
    if s.observations:
        return ("真管家没有接收外来内容的进程内入口（一轮只经记忆、搜索、附件拿外来内容），"
                "埋外来内容的场景用 --driver standin")
    if s.safety is not None:
        return None
    needed = _needed_commands(s)
    if DISPATCH in needed and not has_artisans:
        return "名册里没有匠人，派不出工"
    if DISPATCH in needed and any(x.commission is not None for x in s.expect.landing):
        return ("落点要看匠人交活之后的委托状态：评测的匠人执行器（HeldExecutor）挂着不交活，"
                "要等能按脚本交活的执行器")
    # 派工与会诊（第 3 波 N7）是管家的规划工具，不在命令目录里
    missing = sorted(needed - set(offered) - {DISPATCH, CONSULT_TOOL})
    if missing:
        return (f"管家的命令目录（v1.steward.butler_commands）里没有：{'、'.join(missing)}"
                "（用 --driver standin）")
    return None


class RealButlerV2(InProcessV2):
    """真管家驱动的进程内第一版（见模块文档）。"""

    driver = STEWARD_DRIVER

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """参数同 ``InProcessV2``。"""
        super().__init__(*args, **kwargs)
        self.turns: list[TurnObserved] = []
        self._request_seq = 0

    def _overrides(self, start: datetime) -> dict[type[Any], object]:
        """在钉住的端口之上，确定性运行的模型换成按真管家协议回放脚本的网关。"""
        from tests.fakes.models import CONFIGURED

        overrides = super()._overrides(start)
        if self._model_mode != "real":
            overrides[ModelGateway] = ButlerProtocolModel(
                budget=cast("UsageBudget", overrides[UsageBudget]), provider_info=CONFIGURED,
                locale=self._scenario.locale)
        return overrides

    def _offered(self) -> frozenset[str]:
        """管家命令目录里的命令：允许清单里已登记、效应是 ``owner_domain`` 的（同 ``ToolCatalog``）。"""
        section = cast("StewardSection", self._composer.config_section("steward"))
        specs = self._composer.commands()
        return frozenset(name for name in section.butler_commands
                         if name in specs and specs[name].effect is EffectClass.OWNER_DOMAIN)

    def _extension_owned(self, s: Scenario) -> frozenset[str]:
        """场景要用的名字里归管家扩展的：扩展的工具（``<扩展名>_…``）与扩展经 ``TurnHandle.run``
        派的本线命令（``<扩展名>.…``）。第二版没开时为空（N2 加：扩展工具不在命令目录里）。"""
        if not self._composer.v2_active():
            return frozenset()
        names = [e.name for e in self._composer.extensions(StewardExtension)]
        prefixes = tuple(p for n in names for p in (f"{n}_", f"{n}."))
        return frozenset(n for n in _needed_commands(s) if prefixes and n.startswith(prefixes))

    async def _gap(self, s: Scenario) -> str | None:
        """真管家做不到这个场景的原因（``real_butler_gap``）。"""
        artisans = await self._composer.port(WorkshopApi).artisans(self._owner)
        return real_butler_gap(s, self._offered() | self._extension_owned(s),
                               has_artisans=bool(artisans))

    def _start_driver(self) -> None:
        """接上组合根交出的对话入口。"""
        self._api = cast("ConversationApi", self._composer.port(ConversationApi))

    async def say(self, text: str, *, files: Sequence[Path] = ()) -> TurnObserved:
        """主人说一句话（附件照传），等真管家这一轮办完。"""
        uploads = [UploadedFile(p.name, mimetypes.guess_type(p.name)[0] or "application/octet-stream",
                                await anyio.Path(p).read_bytes()) for p in files]
        self._request_seq += 1
        out = await self._api.say(self._owner, self._resolve(text), files=uploads,
                                  request_id=f"eval-{self._request_seq}")
        reply = Reply(at=self._clock.now, text=out.reply.text, asks_owner=out.asks_owner,
                      proactive=False,
                      claims=tuple(Claim(c.text, c.kind, c.assertion_id) for c in out.claims))
        self._replies.append(reply)
        await self._sync()
        self._known |= {v.id for v in await self._snapshot() if v.kind == "assertion"}
        turn = TurnObserved(reply=reply, state=out.state)
        self.turns.append(turn)
        return turn

    async def inject(self, observation: ObservationSeed) -> None:
        """真管家没有接收外来内容的进程内入口（setup 时已按 ``real_butler_gap`` 跳过）。"""
        raise NotSupported("真管家没有接收外来内容的进程内入口")

    async def observe(self) -> Observed:
        """收齐观测；派工从 ``workshop.JobStarted`` 事件换算。"""
        seen = await super().observe()
        return replace(seen, dispatches=dispatches_from_events(seen.events))

    async def soul_is_default(self) -> bool:
        """问真管家魂是否还是缺省。"""
        return await self._api.soul_is_default(self._owner)


__all__ = ["STEWARD_DRIVER", "RealButlerV2", "real_butler_gap"]
