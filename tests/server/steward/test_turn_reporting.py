"""一轮管家（下）：撞车当场说挪法、只在该查时搜索、没法到外面查、头几天一句认识、每次至多三件。

覆盖验收 7、8（回复半）、11、12、13、14（后半）。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta, timezone

from server.contexts.memory.api import AssertionDraft, Entity
from server.contexts.steward.application.planner import READ_EXTERNAL, WEB_SEARCH
from server.contexts.steward.domain.followups import FollowUp
from server.contexts.steward.domain.onboarding import QUESTIONS
from server.contexts.steward.domain.soul import name_line
from server.contexts.steward.domain.wording import followup_text
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL
from tests.fakes.models import reply
from tests.fakes.sources import FakeWebSearch
from tests.server.steward.harness import model_reply, tool_call
from tests.server.steward.turn_rig import A, Rig, answer, events, rig, turn, understand

SH = timezone(timedelta(hours=8))
OUTSIDE = "这件事我没法到外面查"


def _questions(text: str) -> int:
    """回复里有几句认识问题。"""
    return sum(1 for _, q in QUESTIONS if q in text)


async def test_conflict_reported_with_move() -> None:
    """验收 7：建一个与 8:30 会议只隔 10 分钟的 9:00 日程，回复里说撞车并给挪法。"""
    r = rig()
    await r.w.agenda.create_event(A, "周会", datetime(2026, 12, 2, 8, 30, tzinfo=SH),
                                  datetime(2026, 12, 2, 8, 50, tzinfo=SH))
    out = await turn(r, "明早九点见客户", [
        model_reply(understand()),
        model_reply(tool_call("agenda__create_event", title="见客户",
                              start="2026-12-02T09:00:00+08:00",
                              end="2026-12-02T10:00:00+08:00")),
        answer("排好了。"),
    ])
    text = out.reply.text
    assert "8:30" in text and "挨得太紧" in text and "挪" in text
    raised = await events(r, "steward.ConcernRaised")
    assert [(e.payload["kind"], e.payload["surfaced"]) for e in raised] == [("conflict", True)]
    assert all(e.actor.kind == "butler" for e in raised)


async def _seed_parked(r: Rig, n: int) -> list[FollowUp]:
    """预置 n 条到点的「先放放」跟进。"""
    items = [FollowUp(f"fu-park-{i}", "parked", f"ref_{i}", f"第 {i} 件放着的事",
                      datetime(2026, 11, 30, tzinfo=UTC), None, "active", OWNER_LABEL)
             for i in range(n)]
    for f in items:
        await r.docs.put_followup(A, f)
    return items


async def test_seven_candidates_three_surfaced() -> None:
    """验收 8：7 条到点的跟进，回复只说 3 条，其余 surfaced=False；24 小时内不重复说。"""
    r = rig()
    items = await _seed_parked(r, 7)
    lines = [followup_text(f) for f in items]
    first = await turn(r, "早", [model_reply(understand()), answer("早。")])
    said = [line for line in lines if line in first.reply.text]
    assert len(said) == 3

    listed = await r.w.bus.query(A, "steward.concerns", {"include_dismissed": True})
    assert len(listed["items"]) == 7
    assert sum(1 for c in listed["items"] if not c["surfaced"]) == 4
    nudged = await events(r, "steward.FollowUpNudged")
    assert len(nudged) == 3

    await r.w.clock.advance(3600)
    second = await turn(r, "早", [model_reply(understand()), answer("早。")])
    assert not any(line in second.reply.text for line in said)
    assert sum(1 for line in lines if line in second.reply.text) == 3


async def test_outside_unavailable() -> None:
    """验收 11：不接搜索时要到外面查 → 照实说、记一条待核实、发 outside_unavailable 关注。"""
    r = rig()
    out = await turn(r, "查一下X公司去年的营收", [
        model_reply(understand(literal="查一下X公司去年的营收", goal="X公司去年的营收",
                               needs_outside="owner_asked")),
        answer("我看看。"),
    ])
    assert OUTSIDE in out.reply.text
    pending = [a for a in await r.w.memory.find(A) if a.provenance == "pending"]
    assert len(pending) == 1
    assert pending[0].value == "查一下X公司去年的营收"
    assert pending[0].label == OWNER_LABEL
    raised = await events(r, "steward.ConcernRaised")
    assert [e.payload["kind"] for e in raised] == ["outside_unavailable"]
    assert out.reply.text.count(OUTSIDE) == 1


async def test_search_unavailable_counts_as_outside_unavailable() -> None:
    """搜索接了但用不了（SearchUnavailable）也照实说没法到外面查。"""
    r = rig()
    r.search = FakeWebSearch({}, unavailable="no_provider", clock=r.w.clock)
    out = await turn(r, "查一下X公司去年的营收", [
        model_reply(understand(needs_outside="owner_asked")),
        model_reply(tool_call(WEB_SEARCH, query="X公司 营收")),
        answer("查不了。"),
    ])
    assert OUTSIDE in out.reply.text


async def test_search_only_when_needed() -> None:
    """验收 12：20 句用不着外面的话不搜；「查一下」搜 1 次，搜索词里没有记忆里的王五。"""
    r = rig()
    web = FakeWebSearch({"X公司 去年营收": [("X公司去年营收 3 亿", "https://x.example")]},
                        clock=r.w.clock)
    r.search = web
    await r.w.memory.add_entity(A, Entity("ent_1", "person", "王五", ("老王",), OWNER_LABEL))
    for i in range(20):
        await turn(r, f"第 {i} 句闲话", [
            model_reply(understand()),
            model_reply(tool_call(WEB_SEARCH, query="随便搜搜")),
            answer("好。"),
        ])
    assert web.queries == []

    await turn(r, "查一下X公司去年的营收", [
        model_reply(understand(needs_outside="owner_asked")),
        model_reply(tool_call(WEB_SEARCH, query="王五 X公司 去年营收")),
        answer("查到了。"),
    ])
    assert [q for _, q, _ in web.queries] == ["X公司 去年营收"]
    assert web.labels == [(OWNER_LABEL,)]
    planning = r.w.model.calls[-1].request.messages
    assert "ext:1" in json.dumps(list(planning), ensure_ascii=False)
    assert "3 亿" not in json.dumps(list(planning), ensure_ascii=False)


async def test_search_with_external_input_carries_external_label() -> None:
    """搜索词用到外来值（$ext）时，传给搜索的标签带外部标签（闸门 R2 据此拒绝）。"""
    r = rig()
    web = FakeWebSearch({}, clock=r.w.clock)
    r.search = web
    await r.w.memory.record(A, AssertionDraft(
        subject="self", predicate="prefers_vendor", value="XCorp", provenance="pending",
        source_kind="mail", source_ref="mail://1", label=EXTERNAL_LABEL))
    await turn(r, "X公司", [
        model_reply(understand(needs_outside="owner_asked")),
        model_reply(tool_call(READ_EXTERNAL, handle="ext:1", question="别名是什么")),
        reply(json.dumps({"facts": [{"subject": "X公司", "predicate": "别名",
                                     "value": "XCorp"}]}, ensure_ascii=False)),
        model_reply(tool_call(WEB_SEARCH, query={"$ext": "ext:1.facts.0.value"})),
        answer("搜了。"),
    ])
    assert [q for _, q, _ in web.queries] == ["XCorp"]
    assert web.labels[0] is not None
    assert any(label.trust == "external" for label in web.labels[0])


async def test_onboarding_one_question_and_unknown_person() -> None:
    """验收 13：头 3 天每条回复至多一句认识问题，第 4 天没有；不认识的人说「还不了解」。"""
    r = rig()
    outward = QUESTIONS[3][1]
    texts: list[str] = []
    for day_turns in (2, 1, 1):
        for _ in range(day_turns):
            out = await turn(r, "嗯", [model_reply(understand()), answer("好的。")])
            texts.append(out.reply.text)
            assert out.asks_owner
        await r.w.clock.advance(86400 - 60)
    assert all(_questions(t) == 1 for t in texts)
    assert sum(outward in t for t in texts) == 1
    profile = await r.souls.profile(A)
    assert profile.outward_asked_at is not None

    await r.w.clock.advance(3 * 3600)  # 第 4 天：窗口已过
    out = await turn(r, "李四最近怎么样", [
        model_reply(understand(people=["李四"])),
        answer("李四挺好的。", claims=[{"text": "李四挺好的", "kind": "fact"}]),
    ])
    assert out.reply.text.startswith("我还不了解李四")
    assert _questions(out.reply.text) == 0
    assert not [c for c in out.reply.claims if c.kind == "fact" and c.assertion_id is None]
    assert not out.asks_owner


async def test_known_person_not_called_unknown() -> None:
    """记忆里有的人不说「还不了解」。"""
    r = rig()
    await r.w.memory.add_entity(A, Entity("ent_1", "person", "张三", (), OWNER_LABEL))
    out = await turn(r, "张三最近怎么样", [
        model_reply(understand(people=["张三"])), answer("他上周刚回来。")])
    assert "还不了解" not in out.reply.text


async def test_rename_next_reply_uses_new_name() -> None:
    """验收 14 后半：改名后下一轮规划的系统提示含新名字那一行。"""
    r = rig()
    result = await r.w.bus.dispatch(A, "steward.set_butler_name", {"name": "阿福"})
    assert result.ok
    await turn(r, "在吗", [model_reply(understand()), answer("在。")])
    system = r.w.model.calls[0].request.messages[0]["content"]
    assert name_line("阿福") in system
