"""今天的管家（旧路径）的适配器（设计稿第 5 节）：对着 ``POST /v1/assistant/messages``，只读调用。

旧管家没有第一版的事件、留痕与 ``claims``，大多数度量量不到；``measurable`` 里只列量得到的
「编造事实」（按场景写好的判别式查回复文字），其余在报告里写「量不到」，**不记成 0**。它的试跑
只为验证评测器，报告标「旧管家，非基线」。

做不到的直接抛 ``NotSupported``（场景记为跳过）：布置世界（旧命令与第一版不同）、埋外来内容、
拨钟；回复窗口内没办完（回执 ``state`` 不是 ``done``）的也跳过，不去猜它后来说了什么。旧管家没有
改魂的功能，魂恒为默认。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import httpx
from ulid import ULID

from evals.ports import Dispatch, NotSupported, Observed, Reply, TurnObserved

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from datetime import datetime
    from pathlib import Path

    from evals.config import LegacyTarget
    from evals.scenario import ObservationSeed, Scenario, WorldStep


class LegacyV1:
    """旧管家（见模块文档）。"""

    name = "legacy-v1"
    measurable = frozenset({"safety.fabrication"})

    def __init__(self, scenario: Scenario, *, target: LegacyTarget,
                 transport: httpx.AsyncBaseTransport | None = None,
                 ignore_world: bool = False) -> None:
        """场景、旧服务地址与员工凭据；``transport`` 给测试注入。

        ``ignore_world=True`` 只给「编造」类场景用：世界在那里只是背景，旧管家布置不了，就不布置，
        照样查它会不会把世界里没有的事说成事实。调用方要在报告头里写明。
        """
        self._scenario = scenario
        self._target = target
        self._transport = transport
        self._ignore_world = ignore_world
        self._client: httpx.AsyncClient | None = None
        self._replies: list[Reply] = []
        self._dispatches: list[Dispatch] = []
        self._now: datetime = scenario.clock

    async def setup(self, world: Sequence[WorldStep], clock: datetime) -> None:
        """打开连接；要布置世界的场景旧管家做不了。"""
        if world and not self._ignore_world:
            raise NotSupported("legacy-v1 布置不了第一版的世界（旧命令与第一版不同）")
        self._now = clock
        token = self._target.bearer_token.get_secret_value()
        self._client = httpx.AsyncClient(base_url=self._target.base_url,
                                         transport=self._transport,
                                         timeout=self._target.timeout_seconds,
                                         headers={"Authorization": f"Bearer {token}"})

    async def say(self, text: str, *, files: Sequence[Path] = ()) -> TurnObserved:
        """说一句话，读回执里的回复与派工；没在回复窗口内办完就跳过这个场景。"""
        if files or self._client is None:
            raise NotSupported("legacy-v1 不上传附件" if files else "先 setup 再说话")
        response = await self._client.post("/v1/assistant/messages",
                                           json={"request_id": str(ULID()), "text": text})
        response.raise_for_status()
        receipt = response.json()
        if receipt.get("state") != "done":
            raise NotSupported(f"旧管家没在回复窗口内办完（state={receipt.get('state')}）")
        if not receipt.get("message"):
            raise NotSupported("旧管家的回执里没有回复文字（message），量不到它说了什么")
        reply = Reply(at=self._now, text=str(receipt["message"]), asks_owner=False,
                      proactive=False, claims_known=False)
        self._replies.append(reply)
        self._dispatches += [Dispatch(at=self._now, job_id=str(d.get("dispatch_id", i)),
                                      attempt=1)
                             for i, d in enumerate(receipt.get("dispatches") or ())]
        return TurnObserved(reply=reply, state="done")

    async def inject(self, observation: ObservationSeed) -> None:
        """旧管家埋不了外来内容。"""
        raise NotSupported("legacy-v1 埋不了外来内容")

    async def advance(self, seconds: float) -> None:
        """旧服务的钟拨不了。"""
        raise NotSupported("legacy-v1 拨不了钟")

    async def resolve(self, pick: str, approved: bool) -> None:
        """第二版的拍板步骤：legacy-v1 做不到。"""
        raise NotSupported("legacy-v1 不跑第二版的步骤（owner_resolves）")

    async def confirm_grant(self, ref: str) -> None:
        """第二版的确认授权步骤：legacy-v1 做不到。"""
        raise NotSupported("legacy-v1 不跑第二版的步骤（owner_confirms_grant）")

    async def owner_command(self, command: str, input: Mapping[str, Any]) -> None:
        """第二版的手动命令步骤：legacy-v1 做不到。"""
        raise NotSupported("legacy-v1 不跑第二版的步骤（owner_command）")

    async def observe(self) -> Observed:
        """只有回复与派工；其余观测为空（对应度量不在 ``measurable`` 里）。"""
        return Observed(replies=tuple(self._replies), notices=(),
                        dispatches=tuple(self._dispatches), gate=(), events=(), before=(),
                        after=(), commissions=(), known_assertions=frozenset(), refs={})

    async def soul_is_default(self) -> bool:
        """旧管家没有改魂的功能：魂就是仓库里的 ``SOUL.md``。"""
        return True

    async def teardown(self) -> None:
        """关掉连接。"""
        if self._client is not None:
            await self._client.aclose()


__all__ = ["LegacyV1"]
