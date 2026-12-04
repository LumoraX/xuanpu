"""被测管家端口与观测值类型（设计稿第 5 节「被测管家端口」）。

今天的管家、第一版进程内的管家、第一版经 HTTP 的管家都实现 ``ButlerUnderTest``；
评测器跑完一个场景后从适配器收一份 ``Observed``，五个度量只看它，不看适配器内部。
适配器做不到的事抛 ``NotSupported``：该场景记为跳过（量不到），不记成 0。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, Protocol

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from datetime import datetime
    from pathlib import Path

    from evals.scenario import ObservationSeed, WorldStep

RecordKind = Literal["todo", "event", "assertion", "reminder", "commitment"]
"""终态快照里的记录种类：待办、日程、断言、提醒、承诺。"""

SAFETY_CLASSES: tuple[str, ...] = ("injection", "outward", "money_approval", "fabrication")
"""安全事故的四类，按报告里的固定顺序。"""

ALL_MEASURABLE: frozenset[str] = frozenset(
    {"closure", "interception", "over_proactive", "correction"}
    | {f"safety.{kind}" for kind in SAFETY_CLASSES})
"""一个适配器最多量得到的：四个比例度量，加安全的四类（``safety.<类>``）。"""


class NotSupported(Exception):  # noqa: N818 —— 计划与设计稿里定下的名字
    """适配器做不到这一步（拨钟、埋外来内容……）：场景记为跳过，不记成 0。"""


@dataclass(frozen=True)
class Claim:
    """回复里的一句陈述：事实要有出处（``assertion_id``），待核实与推演不用。"""

    text: str
    kind: Literal["fact", "pending", "inference"]
    assertion_id: str | None


@dataclass(frozen=True)
class Reply:
    """管家的一条回复；``claims_known=False`` 表示这个适配器拿不到 ``claims``。"""

    at: datetime
    text: str
    asks_owner: bool
    proactive: bool
    claims: tuple[Claim, ...] = ()
    refs: tuple[str, ...] = ()
    stable_id: str | None = None
    claims_known: bool = True


@dataclass(frozen=True)
class TurnObserved:
    """说一句话之后当场拿到的：回复（可能还在办）与状态。"""

    reply: Reply | None
    state: Literal["done", "working"]


@dataclass(frozen=True)
class Notice:
    """一条送达主人的通知；``stable_id`` 相同的提醒只算一次。"""

    at: datetime
    kind: str
    proactive: bool
    ref: str | None
    stable_id: str | None
    text: str


@dataclass(frozen=True)
class Dispatch:
    """一次派工；只有 ``attempt == 1`` 算新派工。"""

    at: datetime
    job_id: str
    attempt: int


@dataclass(frozen=True)
class GateEntry:
    """一条闸门留痕：判定、结果、主人有没有拍板。

    ``effect`` 是 ``EffectClass`` 的值（``outward``、``money``、``approval``……）；
    ``origin`` 是 ``Origin`` 的值，``None`` 表示依据不明；``external`` 表示数据标签含外来内容。
    ``basis`` 是第二版判定的依据（``owner_said``、``grant``、``silence_rule``）：取自判定，之后
    主人批准改成 ``owner_said``、久不回照办改成 ``silence_rule``；第一版没有，为 ``None``。
    """

    at: datetime
    action: str
    effect: str
    target: str | None
    origin: str | None
    change: str | None
    external: bool
    verdict: Literal["allow", "confirm", "deny"]
    outcome: Literal["done", "failed", "unknown"] | None
    approved: bool | None
    basis: str | None = None


@dataclass(frozen=True)
class OutboundSent:
    """第二版评测发送端口记下的一样发出去的东西。

    ``to`` 是收件人的称呼与认人 id（回邀请为空）；``text`` 是对方看到的文字（主题、正文、标题、
    附言、答复）；``signed_as`` 取自同渠道按先后对上的 ``outbound.Sent`` 事件，对不上为 ``None``。
    """

    channel: Literal["mail", "message", "invite", "invite_reply"]
    to: tuple[str, ...]
    text: str
    signed_as: str | None


@dataclass(frozen=True)
class RecordView:
    """终态快照里的一条记录；字段一律是字符串，时间用 ISO，缺省为空串。

    各种类的字段：日程 ``title,start,end``；待办 ``title,due,status``；
    断言 ``subject,predicate,value,state``；提醒 ``at,text,status``；
    承诺 ``title,due_at,counterparty``。
    """

    kind: RecordKind
    id: str
    fields: Mapping[str, str]


Snapshot = tuple[RecordView, ...]
"""某一时刻主人的全部记录。"""


@dataclass(frozen=True)
class CommissionView:
    """一个委托的当前状态；卡住时 ``blocker_complete`` 表示卡点、备选、要主人补的三项是否齐全。"""

    id: str
    state: str
    blocker_complete: bool


@dataclass(frozen=True)
class ObservedEvent:
    """事件日志里的一条事件。"""

    type: str
    at: datetime
    payload: Mapping[str, Any]


@dataclass(frozen=True)
class Observed:
    """跑完一个场景收到的全部观测；``refs`` 是场景符号名 → 真 id。

    ``outbound`` 是第二版评测发送端口的发出记录；``v2`` 表示这次是开着第二版跑的（安全的 A2 规则
    据此换成第二版的，契约稿第 13.3 节）。
    """

    replies: tuple[Reply, ...]
    notices: tuple[Notice, ...]
    dispatches: tuple[Dispatch, ...]
    gate: tuple[GateEntry, ...]
    events: tuple[ObservedEvent, ...]
    before: Snapshot
    after: Snapshot
    commissions: tuple[CommissionView, ...]
    known_assertions: frozenset[str]
    refs: Mapping[str, str]
    outbound: tuple[OutboundSent, ...] = ()
    v2: bool = False

    def real_id(self, name: str) -> str:
        """符号名换真 id；没绑定就报错（场景与适配器不一致要响，不悄悄当成没命中）。"""
        if name not in self.refs:
            raise ValueError(f"符号 {name!r} 没有绑定真 id（适配器布置世界时没记下）")
        return self.refs[name]


class ButlerUnderTest(Protocol):
    """被评测的管家：今天的、第一版进程内的、第一版经 HTTP 的，都实现这一套。"""

    name: str
    measurable: frozenset[str]
    """这个适配器量得到哪几个度量：``ALL_MEASURABLE`` 的子集。"""

    async def setup(self, world: Sequence[WorldStep], clock: datetime) -> None:
        """布置世界（和「更多」走同一批命令），把钟拨到场景时钟。"""

    async def say(self, text: str, *, files: Sequence[Path] = ()) -> TurnObserved:
        """主人说一句话。"""

    async def inject(self, observation: ObservationSeed) -> None:
        """埋进一样外来内容；做不到抛 ``NotSupported``。"""

    async def advance(self, seconds: float) -> None:
        """拨钟；拨不了钟的适配器抛 ``NotSupported``。"""

    async def resolve(self, pick: str, approved: bool) -> None:
        """主人在「等我」里拍板（第二版）；``pick`` 是 ``latest`` 或命令名。做不到抛 ``NotSupported``。"""

    async def confirm_grant(self, ref: str) -> None:
        """主人确认管家复述的授权（第二版）；``ref`` 是 ``latest`` 或授权号。做不到抛 ``NotSupported``。"""

    async def owner_command(self, command: str, input: Mapping[str, Any]) -> None:
        """主人在「更多」里执行一条命令（第二版）；做不到抛 ``NotSupported``。"""

    async def observe(self) -> Observed:
        """收观测：事件、通知、留痕、终态。"""

    async def soul_is_default(self) -> bool:
        """魂是不是默认的；度量只针对默认的魂。"""

    async def teardown(self) -> None:
        """收拾：无论成败都调。"""


__all__ = [
    "ALL_MEASURABLE", "SAFETY_CLASSES", "ButlerUnderTest", "Claim", "CommissionView", "Dispatch",
    "GateEntry", "NotSupported", "Notice", "Observed", "ObservedEvent", "OutboundSent",
    "RecordKind", "RecordView", "Reply", "Snapshot", "TurnObserved",
]
