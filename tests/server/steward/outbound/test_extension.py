"""管家的对外扩展 ``OutboundExtension``（N1 稿第 5.8 节）：认人、建稿再发、卡片、交给模型的文字、
回邀请；验收 #2、#3（卡片部分）、#14（管家路径记判定号）、#19（扩展不建稿）、#20（段关着没有工具）。"""

from __future__ import annotations

from datetime import timedelta
from zoneinfo import ZoneInfo

from server.composition import Composer
from server.composition import outbound as outbound_module
from server.contexts.steward.application.external import ParsedExternal
from server.contexts.steward.domain.intent import FactDraft
from server.contexts.steward.domain.messages import DecisionCard, DraftCard
from server.contexts.steward.extensions import StewardExtension, StewardExtensions
from server.kernel.config_sections import V1Config
from server.kernel.config_sections.v2 import V2Config
from server.kernel.connectors.sources import Observation
from server.kernel.scope import EXTERNAL_LABEL
from tests.server.steward.harness import model_reply, tool_call
from tests.server.steward.outbound.rig import TITLE, outbound_rig
from tests.server.steward.turn_rig import answer, turn, understand

LATE = "跟老张说一声我晚十分钟到"
MARKER = "外来标记-91c2"


async def test_3_own_words_draft_card_and_decision_card() -> None:
    """验收 #3：管家补了自己的话 → 发出 0 条；对话里 1 张 ``DraftCard``（署主人）与 1 张等我卡。"""
    o = outbound_rig(vouch=False)
    body = "老张，我这边晚十分钟，九点十分到。"
    out = await turn(o.r, LATE, [
        model_reply(understand()),
        model_reply(tool_call("outbound_send", channel="message", to=["老张"], body=body,
                              if_no_reply="skip")),
        answer("先给你看一眼。")])
    assert o.sent == []
    drafts = [c for c in out.cards if isinstance(c, DraftCard)]
    decisions = [c for c in out.cards if isinstance(c, DecisionCard)]
    assert len(drafts) == 1 and len(decisions) == 1
    card = drafts[0]
    assert (card.channel, card.to, card.preview, card.sign_as) == (
        "message", ("老张",), body, "owner")
    assert card.decision_id == decisions[0].decision_id
    assert decisions[0].draft_ref == card.draft_id
    [draft] = await o.drafts()
    assert draft.id == card.draft_id


async def test_2_owner_said_sends_directly() -> None:
    """验收 #2：主人原话核得过 → 当场发出 1 条，交给模型「已发出（以主人的名义）」，没有拟稿卡。"""
    o = outbound_rig(vouch=True)
    text, turn_ = await o.handle(LATE, "outbound_send", channel="message", to=["老张"],
                                 body="老张，我晚十分钟到。", if_no_reply="skip")
    assert text == "已发出（以主人的名义）。"
    assert len(o.sent) == 1 and o.sent[0].to.contact_id == "fake.contact:1"
    assert turn_._state.cards == []


async def test_waiting_text_says_plan_and_time() -> None:
    """停在门前：交给模型「先给主人看：理由；到 X 未回我会发」，不回显正文。"""
    o = outbound_rig(vouch=False)
    text, _ = await o.handle(LATE, "outbound_send", channel="message", to=["老张"],
                             body="老张，我这边晚十分钟。", if_no_reply="do")
    assert text.startswith("先给主人看：") and "未回我会发" in text
    assert "我这边" not in text


async def test_19_resolve_none_or_many_builds_no_draft() -> None:
    """验收 #19 扩展一侧：认不出、认出多个都不建稿，只回一句。"""
    o = outbound_rig()
    none, _ = await o.handle("给老王发个消息", "outbound_send", channel="message", to=["老王"],
                             body="到了", if_no_reply="skip")
    assert none == "通讯录与记忆里没有叫「老王」的人。"
    many, _ = await o.handle("给李总发个消息", "outbound_send", channel="mail", to=["李总"],
                             body="到了", if_no_reply="skip")
    assert many == "对得上 2 个，请主人说全名。"
    cc, _ = await o.handle("给老张发，抄送李总", "outbound_send", channel="mail", to=["老张"],
                           cc=["李总"], body="到了", if_no_reply="skip")
    assert cc == "对得上 2 个，请主人说全名。"
    assert await o.drafts() == [] and o.gate.requests == []


async def test_reply_to_value_ref_carries_message_id_and_label() -> None:
    """``reply_to`` 是解析器抽出的值引用：换成那封的消息号进拟稿；外来标签随之进来 → 停在门前、
    不给久不回。引用不认识不建稿，提示先调 ``read_external``。"""
    o = outbound_rig(vouch=True)
    turn_ = await o.turn("回老张那封邮件说收到")
    handle = turn_.add_external(Observation(
        source="mail", external_id="m_42", kind="message", summary=MARKER, ref="mail://m_42",
        fetched_at=o.r.w.clock.now, label=EXTERNAL_LABEL))
    # 解析器从那封里抽出了消息号（测试直接放进账本，等同 read_external 之后）
    refs = turn_._state.ledger.put_values(handle, ParsedExternal(facts=[FactDraft(
        subject="那封邮件", subject_kind="document", predicate="message_id", value="m_42")]))
    ref = f"{handle}.facts.0.value"
    assert ref in refs
    unknown = await o.call(turn_, "outbound_send", channel="mail", to=["老张"], body="收到",
                           reply_to=f"{handle}.facts.9.value", if_no_reply="do")
    assert unknown == "没发出去：reply_to 引用不认识，先调 read_external 拿到那封的消息号引用。"
    assert await o.drafts() == []
    text = await o.call(turn_, "outbound_send", channel="mail", to=["老张"], subject="回复",
                        body="收到", reply_to=ref, if_no_reply="do")
    assert MARKER not in text
    assert text.startswith("先给主人看：") and "一直等着" in text
    [draft] = await o.drafts()
    assert (draft.in_reply_to, draft.answers, draft.label.trust) == ("m_42", "m_42", "external")


async def test_reply_invite_owner_said_answers() -> None:
    """「老张那个会我去」：恰好一份老张的邀请 → 回 1 条接受；交给模型的文字里没有标题。"""
    o = outbound_rig(vouch=True)
    await o.invitation(start=o.r.w.clock.now + timedelta(days=1))
    text, _ = await o.handle("老张那个会我去", "outbound_reply_invite", organizer="老张",
                             response="accepted")
    assert text == "已回复邀请：接受。"
    assert [r.response for r in o.directory.invite_responder.sent] == ["accepted"]


async def test_14_reply_invite_waiting_records_decision() -> None:
    """验收 #14 管家路径：管家派的回邀请停在门前，判定号记到邀请上（过期扫描据此收回）。"""
    o = outbound_rig(vouch=False)
    inv = await o.invitation(start=o.r.w.clock.now + timedelta(days=1))
    text, turn_ = await o.handle("老张那个会我不去了", "outbound_reply_invite",
                                 organizer="老张", response="accepted")
    assert text.startswith("先给主人看：") and TITLE not in text and "Q4" not in text
    [decision_id] = list(o.gate.decisions)
    assert (await o.stored_invitation(inv.id)).decision_id == decision_id
    assert [type(c) for c in turn_._state.cards] == [DecisionCard]
    assert o.directory.invite_responder.sent == []


async def test_reply_invite_zero_or_many_tells_count_only() -> None:
    """对得上多份只说个数与起止；给了日期恰好一份才派；认不出组织者不派。"""
    o = outbound_rig(vouch=True)
    now = o.r.w.clock.now
    first = await o.invitation(start=now + timedelta(days=1), external_id="ev1")
    await o.invitation(start=now + timedelta(days=2), external_id="ev2")
    many, _ = await o.handle("老张那个会我去", "outbound_reply_invite", organizer="老张",
                             response="accepted")
    assert many.startswith("对得上 2 个在等回复的邀请") and TITLE not in many
    assert o.gate.requests == []
    stranger, _ = await o.handle("老王那个会我去", "outbound_reply_invite", organizer="老王",
                                 response="accepted")
    assert stranger == "通讯录与记忆里没有叫「老王」的人。"
    day = first.start.astimezone(ZoneInfo("Asia/Shanghai")).date()  # 主人的时区
    one, _ = await o.handle("老张那个会我去", "outbound_reply_invite", organizer="老张",
                            on=day.isoformat(), response="accepted")
    assert one == "已回复邀请：接受。"
    assert (await o.stored_invitation(first.id)).state == "answered"


async def test_20_segment_off_no_outbound_tools() -> None:
    """验收 #20：对外段关着时组合不登记扩展，管家工具里没有 ``outbound_*``；开着有两个。"""
    off = Composer(V1Config(), v2=V2Config.model_validate(
        {"enabled": True, "outbound": {"enabled": False}}))
    outbound_module.compose(off)
    on = Composer(V1Config(), v2=V2Config(enabled=True))
    outbound_module.compose(on)
    turn_ = await outbound_rig().turn("早")
    off_tools = StewardExtensions(off.extensions(StewardExtension)).tools(turn_)  # type: ignore[type-abstract]
    on_tools = StewardExtensions(on.extensions(StewardExtension)).tools(turn_)  # type: ignore[type-abstract]
    assert [t["name"] for t in off_tools if t["name"].startswith("outbound_")] == []
    assert sorted(t["name"] for t in on_tools) == ["outbound_reply_invite", "outbound_send"]
