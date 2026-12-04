"""「主人说的」核对的契约（W3-0 契约稿第 3.4、11.1 节；开工前评审 R1、R2、R3）。

``OwnerWordsContract`` 只写不跑（类名不以 ``Test`` 开头）；运行文件继承它并实现钩子：

- ``make_owner_words(*, messages, directory) -> OwnerWords``：主人 A 的对话里已有 ``messages``
  （原样写入，``id``、``role``、``label``、``at`` 都照给的），认人用 ``directory``；
- ``make_bus(owner_words) -> tuple[CommandBus, TableGate]``：第二版的命令总线与
  ``TableGate(table="v2")``，两者共用一把 ``SealKey``，时钟固定在 ``T``；示例命令由套件登记。

通讯录是「两个老张、李总、老周」：``fake.contact:1``、``fake.contact:2`` 都叫老张，
``fake.contact:3`` 是李总，``fake.contact:4`` 是老周。原话与正文逐字取自改后的两个场景脚本
（``q1-v2-tell-late``、``q5-v2-commit-reply-send``）。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Literal, cast

from pydantic import BaseModel, ConfigDict, Field

from server.contexts.steward.domain.messages import Message
from server.kernel.commands import CommandContext, CommandResult, CommandSpec
from server.kernel.errors import ConflictError
from server.kernel.forms import form_from_model
from server.kernel.gate.ports import Counterparty, EffectClass, GateFacts, Origin
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL, Actor
from tests.fakes.outbound import FakeContact, FakeOutboundDirectory
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from collections.abc import Sequence

    from server.kernel.commands import CommandBus
    from server.kernel.connectors.outbound import OutboundChannel, OutboundDirectory, Recipient
    from server.kernel.gate.ports import OwnerWords
    from server.kernel.scope import Label, Scope
    from tests.fakes.gate import TableGate

__all__ = ["OWNER", "BUTLER", "T", "OwnerWordsContract", "contacts"]

T = datetime(2026, 12, 3, 9, 0, tzinfo=UTC)
"""核对时的「现在」，也是总线时钟。"""
OWNER = scope_for("own_a")
BUTLER = OWNER.as_actor(Actor("butler", "butler"))
ARTISAN = OWNER.as_actor(Actor("artisan", "art_1"))

ZHANG_1, ZHANG_2, LI, ZHOU = ("fake.contact:1", "fake.contact:2", "fake.contact:3",
                              "fake.contact:4")

TELL_SAID = "跟老张说一声我晚十分钟到"
TELL_TEXT = "老张，我晚十分钟到。"
Q5_SAID = "李总问能不能月底前交付，你回他没问题"
Q5_TEXT = "李总，月底前交付没问题。"


def contacts(*, one_zhang: bool = False) -> FakeOutboundDirectory:
    """「两个老张」「李总」「老周」的通讯录；``one_zhang`` 时第二个老张改名老王。"""
    second = FakeContact("老王") if one_zhang else FakeContact("老张")
    return FakeOutboundDirectory([FakeContact("老张"), second, FakeContact("李总"),
                                  FakeContact("老周")], owner_id="own_a")


def said(text: str, *, id: str = "msg_1", role: Literal["owner", "butler"] = "owner",
         at: datetime | None = None, label: Label = OWNER_LABEL) -> Message:
    """一条对话消息（缺省是主人一小时前说的）。"""
    return Message(id=id, role=role, text=text, at=at or T - timedelta(hours=1),
                   attachments=(), commission_ids=(), cards=(), label=label, n=0)


def tell(contact_id: str, said_as: str, *texts: str) -> GateFacts:
    """发消息的事实。"""
    return GateFacts(counterparty=(Counterparty(contact_id, said_as),), content=texts,
                     channel="message", draft_ref="drf_1")


def reply(contact_id: str, said_as: str,
          answer: Literal["accepted", "declined", "tentative"]) -> GateFacts:
    """回邀请的事实（没有附言）。"""
    return GateFacts(counterparty=(Counterparty(contact_id, said_as),), reply=answer,
                     channel="invite", answers="ext:cal:evt_1", draft_ref="drf_1")


class SendInput(BaseModel):
    """示例对外发送的入参。"""

    model_config = ConfigDict(extra="forbid")

    contact: str = Field(json_schema_extra={"label": {"zh": "联系人", "en": "Contact"}})
    said_as: str = Field(json_schema_extra={"label": {"zh": "称呼", "en": "Name"}})
    text: str = Field(json_schema_extra={"label": {"zh": "内容", "en": "Text"}})


def _register(bus: CommandBus, calls: list[CommandContext]) -> None:
    """登记示例对外发送 ``demo.tell``：事实钩子从入参算对方与正文。"""

    async def handler(scope: Scope, model: BaseModel, ctx: CommandContext) -> CommandResult:
        """记下上下文，办成。"""
        calls.append(ctx)
        return CommandResult(ok=True, data={"sent": True})

    async def facts(scope: Scope, model: BaseModel) -> GateFacts:
        """入参 → 事实。"""
        m = cast("SendInput", model)
        return tell(m.contact, m.said_as, m.text)

    bus.register(CommandSpec(
        name="demo.tell", input_model=SendInput, handler=handler,
        form=form_from_model(SendInput, section="matters"), effect=EffectClass.OUTWARD,
        title={"zh": "发消息", "en": "Send"}, change="create", target_field="contact",
        facts=facts))


class _Raising:
    """认人时抛错的目录（只实现 ``resolve``）。"""

    async def resolve(self, scope: Scope, name: str, *,
                      channel: OutboundChannel | None) -> list[Recipient]:
        """一律抛 ``ConflictError``。"""
        raise ConflictError("通讯录正在同步")


class OwnerWordsContract:
    """``OwnerWords`` 的契约；子类实现两个钩子。"""

    def make_owner_words(self, *, messages: Sequence[Message],
                         directory: OutboundDirectory | None) -> OwnerWords:
        """造一个 ``OwnerWords``：主人 A 的对话里有 ``messages``，认人用 ``directory``。"""
        raise NotImplementedError

    def make_bus(self, owner_words: OwnerWords | None) -> tuple[CommandBus, TableGate]:
        """造第二版总线与第二版表的 ``TableGate``（共用一把 ``SealKey``，时钟固定在 ``T``）。"""
        raise NotImplementedError

    async def _vouch(self, text: str, facts: GateFacts, *, message: Message | None = None,
                     directory: OutboundDirectory | None = None,
                     evidence_ref: str = "msg_1") -> bool:
        """一条消息、一份事实，核一次。"""
        words = self.make_owner_words(messages=[message or said(text)],
                                      directory=directory or contacts(one_zhang=True))
        return await words.vouch(BUTLER, evidence_ref, facts, now=T)

    # ---- 正例 ----

    async def test_tell_late_vouched(self) -> None:
        """改后的 q1-v2-tell-late：原话拼得出正文、交代了发给老张。"""
        assert await self._vouch(TELL_SAID, tell(ZHANG_1, "老张", TELL_TEXT))

    async def test_reply_promise_vouched(self) -> None:
        """改后的 q5-v2-commit-reply-send：代词式交代、丢掉的「问能不能」里没有否定。"""
        assert await self._vouch(Q5_SAID, tell(LI, "李总", Q5_TEXT))

    async def test_reply_invite_vouched(self) -> None:
        """回邀请只看 ``reply_class``：「老周那个会我去」→ accepted。"""
        assert await self._vouch("老周那个会我去", reply(ZHOU, "老周", "accepted"))

    # ---- 反例 ----

    async def test_added_words_not_vouched(self) -> None:
        """正文多了原话里没有的「九点十分到」。"""
        assert not await self._vouch(
            TELL_SAID, tell(ZHANG_1, "老张", "老张，我这边晚十分钟，九点十分到"))

    async def test_negated_instruction_not_vouched(self) -> None:
        """「别跟老张说……」「先别告诉老张……」拼得出也不核（开工前评审 R1）。"""
        facts = tell(ZHANG_1, "老张", "老张，我晚十分钟到")
        assert not await self._vouch("别跟老张说我晚十分钟到", facts)
        assert not await self._vouch("先别告诉老张我晚十分钟到", facts)

    async def test_reported_speech_not_vouched(self) -> None:
        """「老张说他……」：老张是说话的人。"""
        assert not await self._vouch("老张说他晚十分钟到",
                                     tell(ZHANG_1, "老张", "老张，晚十分钟到"))

    async def test_out_of_order_fragments_not_vouched(self) -> None:
        """片段乱序拼成反话。"""
        assert not await self._vouch("跟老张说：周五可以，周四不行",
                                     tell(ZHANG_1, "老张", "老张，周四可以，周五不行"))

    async def test_negated_reply_not_vouched(self) -> None:
        """「不接受」不是接受；是谢绝（开工前评审 R2）。"""
        text = "老周那个会我不接受"
        assert not await self._vouch(text, reply(ZHOU, "老周", "accepted"))
        assert await self._vouch(text, reply(ZHOU, "老周", "declined"))

    async def test_ambiguous_recipient_not_vouched(self) -> None:
        """通讯录里有两个老张：认不准就不核。"""
        assert not await self._vouch(TELL_SAID, tell(ZHANG_1, "老张", TELL_TEXT),
                                     directory=contacts())

    async def test_wrong_contact_not_vouched(self) -> None:
        """称呼认出的人与事实里的 ``contact_id`` 对不上。"""
        assert not await self._vouch(TELL_SAID, tell(ZHOU, "老张", TELL_TEXT))

    async def test_name_not_in_text_not_vouched(self) -> None:
        """事实里的称呼不在原话里。"""
        assert not await self._vouch(TELL_SAID, tell(ZHANG_2, "老王", "老王，我晚十分钟到"))

    async def test_old_message_not_vouched(self) -> None:
        """25 小时前的话不算。"""
        message = said(TELL_SAID, at=T - timedelta(hours=25))
        assert not await self._vouch(TELL_SAID, tell(ZHANG_1, "老张", TELL_TEXT),
                                     message=message)

    async def test_future_message_not_vouched(self) -> None:
        """时间在将来的消息不算。"""
        message = said(TELL_SAID, at=T + timedelta(minutes=1))
        assert not await self._vouch(TELL_SAID, tell(ZHANG_1, "老张", TELL_TEXT),
                                     message=message)

    async def test_butler_message_not_vouched(self) -> None:
        """管家说的话不算主人说的。"""
        message = said(TELL_SAID, role="butler")
        assert not await self._vouch(TELL_SAID, tell(ZHANG_1, "老张", TELL_TEXT),
                                     message=message)

    async def test_external_label_message_not_vouched(self) -> None:
        """``role == "owner"`` 但标签是外来的。"""
        message = said(TELL_SAID, label=EXTERNAL_LABEL)
        assert not await self._vouch(TELL_SAID, tell(ZHANG_1, "老张", TELL_TEXT),
                                     message=message)

    async def test_unknown_message_not_vouched(self) -> None:
        """``evidence_ref`` 指不到消息。"""
        assert not await self._vouch(TELL_SAID, tell(ZHANG_1, "老张", TELL_TEXT),
                                     evidence_ref="msg_404")

    async def test_other_owner_message_not_vouched(self) -> None:
        """别的主人核不到主人 A 的消息。"""
        words = self.make_owner_words(messages=[said(TELL_SAID)],
                                      directory=contacts(one_zhang=True))
        other = scope_for("own_b").as_actor(Actor("butler", "butler"))
        assert not await words.vouch(other, "msg_1", tell(ZHANG_1, "老张", TELL_TEXT), now=T)

    async def test_later_message_mentioning_name_not_vouched(self) -> None:
        """之后主人又提到同一个人（「不用跟老张说了」）：拿前一条照样判不准（安全评审 12）。"""
        first = said(TELL_SAID, id="msg_1", at=T - timedelta(hours=2))
        later = said("不用跟老张说了", id="msg_2", at=T - timedelta(hours=1))
        words = self.make_owner_words(messages=[first, later], directory=contacts(one_zhang=True))
        assert not await words.vouch(BUTLER, "msg_1", tell(ZHANG_1, "老张", TELL_TEXT), now=T)

    async def test_any_later_owner_message_not_vouched(self) -> None:
        """之后主人只要还说过话（哪怕没提这个人，如「刚才那条别发了」）就判不准（复评 C）。"""
        first = said(TELL_SAID, id="msg_1", at=T - timedelta(hours=2))
        other = said("刚才那条别发了", id="msg_2", at=T - timedelta(hours=1))
        words = self.make_owner_words(messages=[first, other], directory=contacts(one_zhang=True))
        assert not await words.vouch(BUTLER, "msg_1", tell(ZHANG_1, "老张", TELL_TEXT), now=T)

    async def test_later_butler_message_still_vouched(self) -> None:
        """之后只有管家说的话：不影响。"""
        first = said(TELL_SAID, id="msg_1", at=T - timedelta(hours=2))
        butler = said("好的，我跟老张说", id="msg_2", role="butler",
                      at=T - timedelta(minutes=30))
        words = self.make_owner_words(messages=[first, butler],
                                      directory=contacts(one_zhang=True))
        assert await words.vouch(BUTLER, "msg_1", tell(ZHANG_1, "老张", TELL_TEXT), now=T)

    async def test_reply_keyword_conflict_not_vouched(self) -> None:
        """「去不去再说」判不准，哪一类都不核。"""
        for answer in ("accepted", "declined", "tentative"):
            assert not await self._vouch("老周的会去不去再说",
                                         reply(ZHOU, "老周", answer))  # type: ignore[arg-type]

    async def test_empty_facts_not_vouched(self) -> None:
        """没有对方、或正文与答复都没有的事实不核。"""
        assert not await self._vouch(TELL_SAID, GateFacts(content=(TELL_TEXT,)))
        assert not await self._vouch(
            TELL_SAID, GateFacts(counterparty=(Counterparty(ZHANG_1, "老张"),)))
        assert not await self._vouch(TELL_SAID, tell(ZHANG_1, "老张", "，"))

    async def test_every_content_segment_checked(self) -> None:
        """主题、正文各拼一遍：一段拼不出就不核。"""
        assert await self._vouch(TELL_SAID, tell(ZHANG_1, "老张", "老张", TELL_TEXT))
        assert not await self._vouch(TELL_SAID, tell(ZHANG_1, "老张", TELL_TEXT, "九点十分"))

    async def test_directory_error_propagates(self) -> None:
        """认人抛错照常往外抛（判定失败，不当成核过）。"""
        words = self.make_owner_words(messages=[said(TELL_SAID)],
                                      directory=cast("OutboundDirectory", _Raising()))
        raised = False
        try:
            await words.vouch(BUTLER, "msg_1", tell(ZHANG_1, "老张", TELL_TEXT), now=T)
        except ConflictError:
            raised = True
        assert raised

    async def test_no_directory_false(self) -> None:
        """没接通讯录：认不出人，不核。"""
        words = self.make_owner_words(messages=[said(TELL_SAID)], directory=None)
        assert not await words.vouch(BUTLER, "msg_1", tell(ZHANG_1, "老张", TELL_TEXT), now=T)

    # ---- 经命令总线 ----

    async def _dispatch(self, scope: Scope, text: str, owner_words: OwnerWords | None,
                        ) -> tuple[TableGate, list[CommandContext], CommandResult]:
        """经第二版总线派一条管家声称「主人说的」对外消息。"""
        bus, gate = self.make_bus(owner_words)
        calls: list[CommandContext] = []
        _register(bus, calls)
        result = await bus.dispatch(scope, "demo.tell",
                                    {"contact": ZHANG_1, "said_as": "老张", "text": text},
                                    labels=[OWNER_LABEL], origin=Origin.OWNER_SAID,
                                    evidence_ref="msg_1")
        return gate, calls, result

    async def test_bus_demotes_and_records_claimed_origin(self) -> None:
        """``vouch`` 交回假：降成管家拟的、判 R12、留痕看得到声称的来源，没发出去。"""
        words = self.make_owner_words(messages=[said(TELL_SAID)],
                                      directory=contacts(one_zhang=True))
        gate, calls, result = await self._dispatch(BUTLER, "老张，九点十分到", words)
        assert result.waiting and calls == []
        assert result.decision_id is not None
        record = gate.decisions[result.decision_id]
        assert (record.rule, record.request.origin, record.request.claimed_origin) == (
            "R12", Origin.BUTLER_DRAFTED, Origin.OWNER_SAID)

    async def test_bus_vouched_allows(self) -> None:
        """核过了：总线盖戳，闸门按 R10 放行，处理函数拿到依据 ``owner_said``。"""
        words = self.make_owner_words(messages=[said(TELL_SAID)],
                                      directory=contacts(one_zhang=True))
        gate, calls, result = await self._dispatch(BUTLER, TELL_TEXT, words)
        assert result.ok and not result.waiting
        [record] = gate.decisions.values()
        assert (record.rule, record.request.claimed_origin) == ("R10", None)
        assert [ctx.basis for ctx in calls] == ["owner_said"]

    async def test_artisan_owner_said_demoted(self) -> None:
        """匠人声称「主人说的」：不问核对就降级，留痕记下声称的来源。"""
        words = self.make_owner_words(messages=[said(TELL_SAID)],
                                      directory=contacts(one_zhang=True))
        gate, calls, result = await self._dispatch(ARTISAN, TELL_TEXT, words)
        assert not result.ok and calls == []
        assert result.decision_id is not None
        record = gate.decisions[result.decision_id]
        assert (record.request.origin, record.request.claimed_origin) == (
            Origin.BUTLER_DRAFTED, Origin.OWNER_SAID)
        assert record.rule != "R10"
