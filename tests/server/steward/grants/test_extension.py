"""管家扩展 ``grants``（设计稿第 5.5 节、第 6.1 节第 9 条）：两种理解、复述成卡、上下文、契约。

``TurnHandle`` 用本文件的假件：``run`` 把 ``grants.propose`` 交给接了真命令的第二版总线（以管家
身份），``memory.set_preference`` 只记下来并交回撤回句柄。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from typing import TYPE_CHECKING, Any, ClassVar, cast

from server.composition.grants import add_extension
from server.contexts.steward.domain.messages import GrantCard, UndoCard
from server.contexts.steward.grants.extension import TOOL, GrantsExtension
from server.contexts.steward.grants.reading import classify
from server.contexts.steward.grants.tools import ProposeArgs
from server.kernel.commands import CommandResult
from server.kernel.gate.ports import EffectClass, Origin, UndoHandle
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL
from tests.contracts.steward_extension_suite import StewardExtensionContract
from tests.fakes.outbound import FakeOutboundDirectory
from tests.server.governance.grants.rig import BUTLER, T0
from tests.server.governance.grants.test_commands import CONTACTS, Bench, bench

if TYPE_CHECKING:
    from server.composition import Composer
    from server.contexts.steward.extensions import StewardExtension, TurnHandle
    from server.kernel.scope import Label

EFFECTS = {
    "outbound.respond_invite": EffectClass.COMMITMENT, "outbound.send_mail": EffectClass.OUTWARD,
    "agenda.create_todo": EffectClass.OWNER_DOMAIN, "agenda.update_todo": EffectClass.OWNER_DOMAIN,
    "finance.pay": EffectClass.MONEY, "org.approve": EffectClass.APPROVAL,
}


@dataclass
class FakeTurn:
    """``TurnHandle`` 的假件：主人这一轮说的话、标签、派出的命令与卡片。"""

    b: Bench
    owner_text: str = "以后老周约的会工作时间不冲突直接接"
    tainted: bool = False
    scheduled: bool = False
    message_id: str = "msg_7"
    cards: list[Any] = field(default_factory=list)
    runs: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    @property
    def scope(self) -> Any:
        """管家的作用域。"""
        return BUTLER

    def labels(self, *extra: Label) -> tuple[Label, ...]:
        """本轮标签：染了外来就带外来标签。"""
        return (OWNER_LABEL, EXTERNAL_LABEL) if self.tainted else (OWNER_LABEL,)

    def add_card(self, card: Any) -> None:
        """记下卡片。"""
        self.cards.append(card)

    async def run(self, command: str, payload: dict[str, Any], *,
                  labels: tuple[Label, ...], on_silence: Any = None) -> CommandResult:
        """授权命令走真总线；偏好只记下来、交回撤回句柄。"""
        self.runs.append((command, dict(payload)))
        if command == "memory.set_preference":
            return CommandResult(ok=True, data={}, undo=UndoHandle(
                "undo_pref", T0 + timedelta(days=30)))
        return await self.b.bus.dispatch(BUTLER, command, payload, labels=labels,
                                         origin=Origin.BUTLER_DRAFTED)


def make_ext(b: Bench) -> GrantsExtension:
    """接上装配里的授权服务与有两个老张的通讯录。"""
    directory = FakeOutboundDirectory(CONTACTS)
    return GrantsExtension(grants=lambda: b.rig.service, directory=lambda: directory,
                           effect_of=EFFECTS.get, clock=lambda: b.rig.now)


async def call(ext: GrantsExtension, turn: FakeTurn, **args: Any) -> str:
    """以校验过的入参调工具。"""
    return await ext.handle(cast("TurnHandle", turn), TOOL, ProposeArgs.model_validate(args))


ZHOU_ACCEPT = {"actions": ["outbound.respond_invite"], "people": ["老周"],
               "conditions": [{"kind": "working_hours",
                               "params": {"start": "09:00", "end": "18:00", "weekdays": "1-5"}},
                              {"kind": "no_conflict", "params": {}}]}


async def test_standing_accept_becomes_proposed_card() -> None:
    """「以后老周约的会工作时间不冲突直接接」→ 一张待确认的授权卡，到期现在加 90 天。"""
    b = bench()
    ext, turn = make_ext(b), FakeTurn(b)
    text = await call(ext, turn, **ZHOU_ACCEPT)
    cards = [c for c in turn.cards if isinstance(c, GrantCard)]
    assert len(cards) == 1
    card = cards[0]
    assert (card.reading, card.state) == ("grant", "proposed")
    assert card.until.isoformat() == "2027-03-01T15:59:59+00:00"  # 现在加 90 天那天的本地末刻
    assert card.counterparty == ("老周",) and "不和已有日程冲突" in card.conditions
    assert "按长期授权理解" in text and "确认" in text
    assert [c for c, _ in turn.runs] == ["grants.propose"]
    assert turn.runs[0][1]["source_message_id"] == "msg_7"


async def test_owner_domain_is_preference() -> None:
    """「以后整理待办这种小事别问我」→ 一次偏好、一张撤回卡、没有授权卡。"""
    b = bench()
    ext = make_ext(b)
    turn = FakeTurn(b, owner_text="以后整理待办这种小事别问我")
    text = await call(ext, turn, actions=["agenda.create_todo", "agenda.update_todo"])
    assert [c for c, _ in turn.runs] == ["memory.set_preference"]
    payload = turn.runs[0][1]
    assert payload["predicate"] == "pref.no_ask.agenda"
    assert payload["applies_to"] == "owner_domain" and payload["value"] == turn.owner_text
    assert [type(c) for c in turn.cards] == [UndoCard]
    assert text.startswith("按偏好理解")


async def test_money_never_granted() -> None:
    """「以后报销直接付」→ 什么都不建，回复说不能长期授权。"""
    b = bench()
    turn = FakeTurn(b, owner_text="以后报销直接付")
    text = await call(make_ext(b), turn, actions=["finance.pay"], people=["财务"])
    assert "不能长期授权" in text and turn.runs == [] and turn.cards == []


async def test_unjudgeable_condition_no_card() -> None:
    """「重要的会直接接」→ 不建卡，回复说判不了、问要不要按人来。"""
    b = bench()
    turn = FakeTurn(b, owner_text="重要的会你直接接")
    text = await call(make_ext(b), turn, actions=["outbound.respond_invite"],
                      unjudgeable=["重要的"])
    assert "没法自己判断" in text and "按人" in text
    assert turn.runs == [] and turn.cards == []


async def test_two_laozhang_asks_which() -> None:
    """两个「老张」→ 不建卡、问是哪位；认不出的人、没说对谁也都不建。"""
    b = bench()
    ext = make_ext(b)
    for people, expect in ((["老张"], "哪位老张"), (["老王"], "认不出"), ([], "对谁")):
        turn = FakeTurn(b)
        text = await call(ext, turn, actions=["outbound.respond_invite"], people=people)
        assert expect in text and turn.runs == [] and turn.cards == []


async def test_mixed_split_into_two_readings() -> None:
    """一句话里两类事拆开：偏好一张撤回卡、授权一张授权卡，各一句说明。"""
    b = bench()
    turn = FakeTurn(b)
    text = await call(make_ext(b), turn, actions=["agenda.create_todo", "outbound.respond_invite"],
                      people=["老周"])
    assert {type(c) for c in turn.cards} == {UndoCard, GrantCard}
    assert "按偏好理解" in text and "按长期授权理解" in text


async def test_tool_hidden_when_tainted_or_scheduled() -> None:
    """本轮染了外来、或到点的一轮：工具不出现。"""
    b = bench()
    ext = make_ext(b)
    assert [t.name for t in ext.planner_tools(cast("TurnHandle", FakeTurn(b)))] == [TOOL]
    for turn in (FakeTurn(b, tainted=True), FakeTurn(b, scheduled=True)):
        assert ext.planner_tools(cast("TurnHandle", turn)) == []


async def test_context_lists_active_with_days_left() -> None:
    """规划上下文：生效的授权每条一行「复述（还剩 N 天）」，标签是主人；没有时为 None。"""
    b = bench()
    ext = make_ext(b)
    assert await ext.context(BUTLER, "") is None
    await b.owner("grants.create", {"actions": ["outbound.respond_invite"], "people": "老周",
                                    "until": "2026-12-31"})
    block = await ext.context(BUTLER, "")
    assert block is not None and block.title == "生效的长期授权"
    assert len(block.lines) == 1 and block.lines[0].endswith("（还剩 30 天）")
    assert block.labels == (OWNER_LABEL,)


def test_condition_params_not_defaulted() -> None:
    """工作时间缺键、次数不是 1–50：入参校验不过（不替主人补默认值）。"""
    import pytest
    from pydantic import ValidationError

    for bad in ({"kind": "working_hours", "params": {"start": "09:00"}},
                {"kind": "max_per_week", "params": {"n": "很多"}},
                {"kind": "max_per_week", "params": {"n": "0"}},
                {"kind": "no_conflict", "params": {"x": "1"}}):
        with pytest.raises(ValidationError):
            ProposeArgs.model_validate({"actions": ["outbound.respond_invite"],
                                        "conditions": [bad]})


def test_classify() -> None:
    """分流只看效应。"""
    assert classify(["finance.pay", "agenda.create_todo"], EFFECTS.get).verdict == "refuse"
    assert classify(["nope.x"], EFFECTS.get).unknown == ("nope.x",)
    split = classify(["agenda.create_todo", "outbound.send_mail"], EFFECTS.get)
    assert (split.preference, split.grant) == (("agenda.create_todo",), ("outbound.send_mail",))


class TestGrantsExtensionContract(StewardExtensionContract):
    """真扩展过管家扩展点契约。"""

    segment: ClassVar[str] = "grants"

    def make_extension(self) -> StewardExtension:
        """接一套授权装配的扩展。"""
        return make_ext(bench())

    def register(self, composer: Composer) -> None:
        """组合模块登记扩展的那一步。"""
        b = bench()
        add_extension(composer, lambda: b.rig.service)

    def sample_call(self) -> tuple[str, dict[str, Any]]:
        """一个判不了的限定：交回一句话、不派命令。"""
        return TOOL, {"actions": ["outbound.respond_invite"], "people": ["老周"],
                      "unjudgeable": ["重要的"]}

    async def test_no_external_text_in_handle_result(self) -> None:
        """覆盖契约同名用例：染了外来内容的一轮本线不给工具（设计稿第 5.5 节，外来内容不能动授权），
        契约里「经登记表执行」那一步在这里做不到；改为断言工具不出现，且直接调 ``handle`` 交回的
        结果里没有外来原文。契约变更请求见设计稿第 8 节末。"""
        from server.contexts.steward.extensions import StewardExtensions
        from server.kernel.connectors.sources import Observation
        from tests.contracts.steward_extension_suite import MARKER, _at, _turn_handle
        from tests.server.steward.turn_rig import rig

        turn = await _turn_handle(rig())
        turn.add_external(Observation(
            source="mail", external_id="m_1", kind="message", summary=MARKER,
            ref="mail://m_1", fetched_at=_at(turn), label=EXTERNAL_LABEL))
        ext = self.make_extension()
        assert StewardExtensions([ext]).tools(turn) == []
        name, args = self.sample_call()
        out = await ext.handle(turn, name, ProposeArgs.model_validate(args))
        assert MARKER not in out
