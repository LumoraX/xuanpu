"""管家对外扩展的测试台：管家线（``turn_rig``）接上第二版总线与对外上下文的命令。

``outbound_rig(vouch=…)`` 造一套：第二版表的 ``TableGate``（久不回用 ``FakeSilence``，给 24 小时）、
内存暂存、``FakeOwnerWords``（``vouch`` 定核不核得过「主人说的」）、对外上下文的八条命令与三条查询、
假认人目录（老张、周明、两个李强）与 ``OutboundExtension``。管家一轮用 ``turn_rig.turn``；
``OutboundRig.handle(...)`` 不跑模型、直接执行一个扩展工具，交回给模型看的文字。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from server.contexts.governance import events as _gov_events  # noqa: F401 —— 登记治理事件
from server.contexts.outbound import events as _events  # noqa: F401 —— 登记对外事件
from server.contexts.outbound.adapters.documents import OutboundDocuments
from server.contexts.outbound.application.ports import OutboundPorts
from server.contexts.outbound.application.views import OutboundReader
from server.contexts.outbound.domain.invitation import observe
from server.contexts.outbound.forms import command_specs, query_specs
from server.contexts.steward.application.acting import ButlerActions, ToolCatalog
from server.contexts.steward.application.planner import ToolCall
from server.contexts.steward.application.progress import TurnProgress
from server.contexts.steward.application.turn_tools import TurnState
from server.contexts.steward.extensions import StewardExtensions, TurnHandle
from server.contexts.steward.outbound.extension import OutboundExtension
from server.kernel.commands import InMemoryCommandBus
from server.kernel.commands_deferred import DocumentDeferredStore
from server.kernel.config_sections.v2_outbound import OutboundSection
from server.kernel.gate.ports import SilencePlan
from server.kernel.gate.seal import SealKey
from server.kernel.scope import EXTERNAL_LABEL
from tests.fakes.gate import FakeOwnerWords, FakeSilence, FakeUndo, TableGate
from tests.fakes.models import FakeBudget
from tests.fakes.outbound import FakeContact, FakeOutboundDirectory
from tests.fakes.scope import FakeScopeIssuer
from tests.server.outbound.rig import FixedOutward
from tests.server.steward.turn_rig import A, rig, say

if TYPE_CHECKING:
    from datetime import datetime

    from server.contexts.outbound.domain.invitation import ReceivedInvitation
    from server.kernel.gate.ports import GateRequest
    from tests.server.steward.turn_rig import Rig

CONTACTS = (
    FakeContact("张伟", aliases=("老张",), address="zhang.wei@example.com"),   # fake.contact:1
    FakeContact("周明", aliases=("老周",), address="ou_zhouming"),             # fake.contact:2
    FakeContact("李强", aliases=("李总",), address="li1@example.com"),         # fake.contact:3
    FakeContact("李强", aliases=("李总",), address="li2@example.com"),         # fake.contact:4
)
ZHANG, ZHOU = "fake.contact:1", "fake.contact:2"
TITLE = "Q4 预算评审（机密）"
"""收到的邀请的外来标题：交给模型的文字里不该出现。"""


@dataclass
class OutboundRig:
    """接好的管家线、第二版总线与对外上下文。"""

    r: Rig
    gate: TableGate
    words: FakeOwnerWords
    directory: FakeOutboundDirectory
    ports: OutboundPorts
    extension: OutboundExtension
    extensions: StewardExtensions

    @property
    def sent(self) -> list[Any]:
        """假发消息器发出去的。"""
        return self.directory.message_sender.sent

    async def drafts(self) -> list[Any]:
        """这位主人的全部拟稿。"""
        return await OutboundDocuments(self.r.w.storage.documents).drafts(A, state=None,
                                                                         limit=50)

    async def turn(self, owner_text: str) -> TurnHandle:
        """主人说了一句的一轮的把手（扩展工具已给出）。"""
        msg = await say(self.r, owner_text)
        catalog = ToolCatalog(lambda: self.r.w.bus._commands, allow=())
        state = TurnState(scope=A, message=msg, progress=TurnProgress(self.r.docs, A, msg.id))
        turn = TurnHandle(state, ButlerActions(lambda: self.r.w.bus, catalog, v2=True))
        self.extensions.tools(turn)
        return turn

    async def call(self, turn: TurnHandle, tool: str, **args: Any) -> str:
        """在这一轮里执行一个扩展工具，交回给模型的文字。"""
        return await self.extensions.handle(turn, ToolCall("c_1", tool, args, None))

    async def handle(self, owner_text: str, tool: str, **args: Any) -> tuple[str, TurnHandle]:
        """主人说了一句的一轮里直接执行一个扩展工具，交回给模型的文字与这一轮的把手。"""
        turn = await self.turn(owner_text)
        return await self.call(turn, tool, **args), turn

    async def invitation(self, *, start: datetime, organizer_id: str | None = ZHANG,
                         external_id: str = "ev1") -> ReceivedInvitation:
        """存一份等主人回复的邀请（扫描是对外上下文的事，这里直接写）。"""
        inv, _ = observe(None, source_id="google.calendar", external_id=external_id,
                         title=TITLE, start=start, end=start + timedelta(hours=1),
                         organizer_id=organizer_id, organizer_name="张伟",
                         my_response="needs_action", label=EXTERNAL_LABEL,
                         now=self.r.w.clock.now)
        async with self.r.w.storage.unit_of_work(A) as uow:
            await OutboundDocuments(uow.documents).put_invitation(A, inv, expected=None)
        return inv

    async def stored_invitation(self, invitation_id: str) -> ReceivedInvitation:
        """读一份邀请。"""
        stored = await OutboundDocuments(self.r.w.storage.documents).invitation(A, invitation_id)
        assert stored is not None
        return stored.value


def outbound_rig(*, vouch: bool = True) -> OutboundRig:
    """造一套；``vouch`` 定「主人说的」核不核得过。"""
    holder: dict[str, Rig] = {}

    def now() -> datetime:
        """世界的时钟（世界造好后才有）。"""
        return holder["r"].w.clock.now

    key = SealKey()
    gate = TableGate(FakeBudget(), silence=_PlanSilence(), table="v2", clock=now,
                     seal_key=key)
    words = FakeOwnerWords(vouch)
    store = DocumentDeferredStore(lambda: holder["r"].w.storage, clock=now)
    bus = InMemoryCommandBus(gate, deferred=store, owner_words=words, clock=now, seal_key=key,
                             v2=True, blobs=lambda: holder["r"].w.storage.blobs)
    directory = FakeOutboundDirectory(CONTACTS, owner_id="own_a")
    issuer = FakeScopeIssuer()
    box: dict[str, OutboundPorts] = {}
    ext = OutboundExtension(api=lambda: OutboundReader(box["ports"]), directory=lambda: directory,
                            profiles=lambda: holder["r"].w.profiles)
    exts = StewardExtensions([ext])
    r = rig(bus=bus, v2=True, extensions=lambda: exts)
    holder["r"] = r
    ports = OutboundPorts(
        storage=lambda: r.w.storage, gate=lambda: gate, undo=lambda: FakeUndo(r.w.clock, bus),
        directory=lambda: directory, outward=FixedOutward, profiles=lambda: r.w.profiles,
        issuer=lambda: issuer, clock=now, settings=OutboundSection())
    box["ports"] = ports
    for spec in command_specs(ports):
        bus.register(spec)
    for query in query_specs(ports):
        bus.register_query(query)
    return OutboundRig(r, gate, words, directory, ports, ext, exts)


class _PlanSilence(FakeSilence):
    """久不回的到点时刻按当时的时钟算：24 小时后。"""

    async def plan(self, request: GateRequest, *, now: datetime) -> SilencePlan | None:
        """记下请求，交回 24 小时后到点。"""
        self.calls.append(request)
        return SilencePlan(wait_until=now + timedelta(hours=24), remind_at=None)


__all__ = ["CONTACTS", "TITLE", "ZHANG", "ZHOU", "OutboundRig", "outbound_rig"]
