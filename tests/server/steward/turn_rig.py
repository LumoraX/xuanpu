"""一轮管家（下）与跟进的测试接线：真的注意力预算、真的跟进、真的匠人回报，其余是假实现。

``rig()`` 造好世界、登记假 agenda 命令与管家线自己的命令与查询；``turn()`` 像对话服务那样写下
主人的话、跑一轮、再把回复写进对话（下一轮的「最近对话」里才看得到）。``emit()`` 以给定作用域
追加一条事件并等处理器跑完。
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import count
from typing import TYPE_CHECKING, Any

from server.contexts.agenda import events as _agenda_events  # noqa: F401 —— 登记 agenda 事件
from server.contexts.steward.adapters.documents import StewardDocuments
from server.contexts.steward.application.acting import ButlerActions, ToolCatalog
from server.contexts.steward.application.attention import StoredAttentionBudget
from server.contexts.steward.application.commissions import CommissionReports
from server.contexts.steward.application.filing import Filing
from server.contexts.steward.application.followups import FollowUps
from server.contexts.steward.application.planner import REPLY, UNDERSTAND
from server.contexts.steward.application.soul_service import SoulService
from server.contexts.steward.application.turn import TurnRunner
from server.contexts.steward.commission import events as _commission_events  # noqa: F401
from server.contexts.steward.domain.messages import Message
from server.contexts.steward.forms import command_specs, query_specs
from server.contexts.steward.inquiry.application.search import PolicySource
from server.kernel.commands import CommandBus
from server.kernel.config_sections.steward import StewardSection
from server.kernel.gate.ports import UndoRegistry
from server.kernel.scope import OWNER_LABEL, ScopeIssuer
from tests.fakes.scope import scope_for
from tests.server.steward.harness import (
    make_world,
    model_reply,
    register_agenda_commands,
    tool_call,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from server.contexts.steward.application.ports import TurnOutcome
    from server.kernel.commands import InMemoryCommandBus
    from server.kernel.connectors.sources import WebSearch
    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.models.ports import ModelResponse
    from server.kernel.scope import Label, Scope
    from tests.server.steward.harness import World

A = scope_for("own_a")
_ids = count(1)


class _NoConversation:
    """查询 ``steward.conversation_search`` 用不到的替身。"""

    async def search(self, scope: Scope, q: str) -> list[Message]:
        """这里的测试不搜对话。"""
        raise AssertionError("这里的测试不搜对话")


@dataclass
class Rig:
    """一套接好的管家线。"""

    w: World
    docs: StewardDocuments
    souls: SoulService
    attention: StoredAttentionBudget
    followups: FollowUps
    reports: CommissionReports
    runner: TurnRunner
    section: StewardSection
    search: WebSearch | None = None


def rig(*, section: StewardSection | None = None, bus: InMemoryCommandBus | None = None,
        v2: bool = False, **runner: Any) -> Rig:
    """造世界并接好一轮管家、跟进与匠人回报；搜索缺省不接（``r.search`` 可换）。

    ``bus`` 换掉世界的命令总线（第二版的总线）；``v2`` 让管家派命令走第二版
    （``ButlerActions(v2=True)``）。``runner`` 原样加给 ``TurnRunner``（扩展点、规划规则等第二版的
    可选参数）。
    """
    w = make_world()
    if bus is not None:
        w.bus = bus
        w.ports[CommandBus] = bus
    register_agenda_commands(w)
    section = section or StewardSection()
    now = lambda: w.clock.now  # noqa: E731
    docs = StewardDocuments(lambda: w.storage, clock=now)
    souls = SoulService(docs, clock=now)
    undo: Any = w.ports[UndoRegistry]
    for s in command_specs(souls=lambda: souls, docs=lambda: docs, undo=lambda: undo, clock=now):
        w.bus.register(s)
    for q in query_specs(docs=lambda: docs, conversation=lambda: _NoConversation(),  # type: ignore[arg-type,return-value]
                         souls=lambda: souls):
        w.bus.register_query(q)
    catalog = ToolCatalog(lambda: w.bus._commands, allow=section.butler_commands)
    actions = ButlerActions(lambda: w.bus, catalog, v2=v2)
    filing = Filing(actions=actions, bus=lambda: w.bus, vault=lambda: w.vault,
                    memory=lambda: w.memory, storage=lambda: w.storage, docs=docs)
    issuer: Any = w.ports[ScopeIssuer]
    attention = StoredAttentionBudget(docs, max_surfaced=section.max_surfaced,
                                      dedupe_hours=section.surface_dedupe_hours)
    followups = FollowUps(docs, commission=lambda: w.commission, agenda=lambda: w.agenda,
                          notifier=lambda: w.notifier, attention=attention,
                          issuer=lambda: issuer, profiles=lambda: w.profiles, section=section,
                          clock=now)
    reports = CommissionReports(docs, commission=lambda: w.commission,
                                workshop=lambda: w.workshop, model=lambda: w.model,
                                notifier=lambda: w.notifier, issuer=lambda: issuer,
                                section=section, clock=now)
    # 搜索词清洗依据缺省是 N4 的 PolicySource（同组合根）；``runner`` 里给了 ``policies`` 就用给的
    policies = runner.pop("policies", None) or PolicySource(memory=lambda: w.memory,
                                                            profiles=lambda: w.profiles)
    r = Rig(w, docs, souls, attention, followups, reports, None, section)  # type: ignore[arg-type]
    r.runner = TurnRunner(
        docs=docs, souls=souls, filing=filing, actions=actions, catalog=catalog,
        model=lambda: w.model, commission=lambda: w.commission, workshop=lambda: w.workshop,
        agenda=lambda: w.agenda, memory=lambda: w.memory, web_search=lambda: r.search,
        policies=policies, attention=attention, followups=followups, profiles=lambda: w.profiles,
        section=section, clock=now, sources=lambda: w.directory, bus=lambda: w.bus, **runner)
    return r


def understand(**extra: Any) -> dict[str, Any]:
    """一次领会调用（缺省是不开委托、不用到外面的普通一句）。"""
    args: dict[str, Any] = {"literal": "一句话", "goal": "办这句话", "confidence": 0.9,
                            "is_commission": False}
    args.update(extra)
    return tool_call(UNDERSTAND, **args)


def answer(text: str, **extra: Any) -> ModelResponse:
    """收口的一次 ``reply``。"""
    return model_reply(tool_call(REPLY, text=text, **extra))


async def say(r: Rig, text: str, *, role: str = "owner") -> Message:
    """往对话里写一条话（主人或管家）。"""
    m = Message(id=f"msg_{next(_ids)}", role=role, text=text,  # type: ignore[arg-type]
                at=r.w.clock.now, attachments=(), commission_ids=(), cards=(),
                label=OWNER_LABEL, n=0)
    return await r.docs.append_message(A, m)


async def turn(r: Rig, text: str, script: Sequence[ModelResponse]) -> TurnOutcome:
    """主人说一句、按脚本跑一轮，回复像对话服务那样写回对话。"""
    msg = await say(r, text)
    r.w.model.script = list(script)
    out = await r.runner.run(A, msg)
    reply = Message(id=f"msg_{next(_ids)}", role="butler", text=out.reply.text,
                    at=r.w.clock.now, attachments=(), commission_ids=out.commission_ids,
                    cards=out.cards, label=out.label, n=0, asks_owner=out.asks_owner,
                    reply_to=msg.id)
    await r.docs.append_message(A, reply)
    return out


async def emit(r: Rig, scope: Scope, type_: str, payload: dict[str, Any], *,
               commission_id: str | None = None, label: Label = OWNER_LABEL) -> None:
    """以 ``scope`` 追加一条事件，等处理器跑完。"""
    async with r.w.storage.unit_of_work(scope) as uow:
        uow.events.append(type_, payload, label=label, commission_id=commission_id)
    await r.w.events.idle()


async def events(r: Rig, type_: str) -> list[EventEnvelope]:
    """本主人某类事件。"""
    reader: Any = r.w.storage
    found: list[EventEnvelope] = await reader.read(A, types=[type_])
    return found
