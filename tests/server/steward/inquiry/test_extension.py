"""管家扩展 ``inquiry``（设计稿第 5.2–5.4、5.9 节）：真的一轮里判定、工具、预算、不回显、线索；过扩展点契约。"""

from __future__ import annotations

import json
from datetime import timedelta
from typing import TYPE_CHECKING, Any, ClassVar

from server.composition.inquiry import add_extension
from server.contexts.memory.api import Entity
from server.contexts.steward.domain.search_terms import scrub
from server.contexts.steward.extensions import PlannerTool
from server.contexts.steward.inquiry.extension import CHECK, RESEARCH, CheckArgs
from server.kernel.config_sections.v2_inquiry import InquirySection
from server.kernel.scope import OWNER_LABEL
from tests.contracts.steward_extension_suite import StewardExtensionContract
from tests.fakes.web import FakeWebReader
from tests.server.steward.harness import model_reply, tool_call
from tests.server.steward.inquiry.composed import MARKER, PageModel, SpySearch, page
from tests.server.steward.inquiry.turns import make_extension, turn_world
from tests.server.steward.turn_rig import A, answer, emit, rig, turn, understand

if TYPE_CHECKING:
    from server.composition import Composer
    from server.contexts.steward.extensions import StewardExtension, TurnHandle
    from tests.server.steward.inquiry.turns import Bits

YUNFAN = "周四去云帆科技谈合作，这家公司我不太清楚，靠谱吗？"
U1, U2 = "https://www.qcc.com/yunfan", "https://news.sina.com.cn/yunfan"


def planner_inputs(b: Bits) -> str:
    """规划模型收到的全部消息（序列化），用来查外来原文有没有漏进去。"""
    return json.dumps([c.request.messages for c in b.r.w.model.calls], ensure_ascii=False,
                      default=str)


def tool_names(b: Bits, call: int) -> list[str]:
    """第几次规划调用给出的工具名。"""
    return [t["name"] for t in b.r.w.model.calls[call].request.tools]


async def add_person(b: Bits, name: str) -> None:
    """记忆里认识一个人。"""
    await b.r.w.memory.add_entity(A, Entity(f"ent_{name}", "person", name, (), OWNER_LABEL))


async def test_owner_asked_check_scrubs_records_and_never_echoes() -> None:
    """主人问「靠谱吗」：给 inquiry_check；搜索词删掉没提的人名（A5）；记成待核实；外来原文不回显。"""
    b = turn_world(results={"云帆科技": [U1, U2]},
                   pages={U1: page(U1, f"{MARKER}A 轮融资|A轮"), U2: page(U2, f"{MARKER}A 轮|A轮")})
    await add_person(b, "老陈")
    out = await turn(b.r, YUNFAN, [
        model_reply(understand()),
        model_reply(tool_call(CHECK, question="云帆科技靠谱吗", subject="云帆科技", aspect="融资",
                              terms=["云帆科技 老陈 融资"])),
        answer("查到两处说法一致，都是待核实。")])
    assert CHECK in tool_names(b, 1)
    policy = await b.ext._d.policies.policy(A, YUNFAN)
    assert b.spy.queries == [scrub("云帆科技 老陈 融资", policy).query] == ["云帆科技 融资"]
    assert MARKER not in planner_inputs(b)
    assert len(b.memory.records) == 2 and b.memory.confirms == []
    assert all(p["provenance"] == "pending" for p, _, _ in b.memory.records)
    cards = [c for c in out.cards if type(c).__name__ == "InquiryCard"]
    assert len(cards) == 1 and cards[0].agreeing_sources == 2
    assert any(MARKER in f for f in cards[0].findings)  # 卡片里可以有
    assert "两处说法一致" in planner_inputs(b)
    assert len(await b.events("steward.InquiryOpened")) == 1


async def test_second_check_in_turn_does_not_search() -> None:
    """一轮第二次 inquiry_check：交回「这一轮已经查过了」，不再搜。"""
    b = turn_world(results={"云帆科技": [U1]}, pages={U1: page(U1, "说法|1")})
    call = tool_call(CHECK, question="q", subject="云帆科技", terms=["云帆科技"])
    await turn(b.r, YUNFAN, [model_reply(understand()), model_reply(call),
                             model_reply(dict(call, id="c2")), answer("好")])
    assert len(b.spy.queries) == 1


async def test_casual_lead_quiet_then_revived() -> None:
    """「老周好像换工作了」：0 搜、0 通知、0 InquiryOpened、1 个 InquiryShelved(not_urgent)；
    三天后再提老周、判成现在查：上下文里有这条线索，inquiry_check 带上它，原线索转 resolved。"""
    b = turn_world(results={"老周": [U1]}, pages={U1: page(U1, "老周在盛岳资本任职|盛岳资本")})
    await turn(b.r, "老周好像换工作了", [model_reply(understand(people=["老周"])), answer("嗯。")])
    assert b.spy.queries == [] and b.r.w.notifier.sent == []
    assert await b.events("steward.InquiryOpened") == []
    assert [e.payload["reason"] for e in await b.events("steward.InquiryShelved")] == \
        ["not_urgent"]
    assert CHECK not in tool_names(b, 1)
    await b.r.w.clock.advance(timedelta(days=3).total_seconds())
    await turn(b.r, "下周见老周，他现在在哪家公司任职？", [
        model_reply(understand(people=["老周"])),
        model_reply(tool_call(CHECK, question="老周在哪任职", subject="老周", aspect="任职",
                              terms=["老周 任职"])),
        answer("查到了，待核实。")])
    assert "线索：老周好像换工作了（还没查）" in planner_inputs(b)
    rows = await b.inquiries()
    assert len(rows) == 1 and rows[0]["state"] == "resolved"


async def test_none_verdict_lowers_outside_and_hides_tools() -> None:
    """代码判不该查：本线工具不给，L8 的 web_search 也不给（模型说要查也不行）。"""
    b = turn_world()
    await turn(b.r, "今天天气不错，心情很好", [
        model_reply(understand(needs_outside="owner_asked")), answer("是啊。")])
    names = tool_names(b, 1)
    assert CHECK not in names and "web_search" not in names


async def test_no_outside_says_so_and_notes_lead() -> None:
    """搜索没接：判定文字要求明说「没法到外面查」，记一条 shelved(no_outside)。"""
    b = turn_world(search=False)
    await turn(b.r, "帮我查一下云帆科技的融资情况", [model_reply(understand()),
                                                answer("这件事我没法到外面查。")])
    assert "没法到外面查" in planner_inputs(b)
    assert [e.payload["reason"] for e in await b.events("steward.InquiryShelved")] == \
        ["no_outside"]


async def test_near_cap_owner_asked_says_budget_and_gap_stays_quiet() -> None:
    """快到用量上限：主人问的不搜、回一句「用量上限」；明摆着要查的不搜、不通知。"""
    b = turn_world(results={"云帆科技": [U1]})
    b.r.w.budget.current = "near_cap"
    await turn(b.r, YUNFAN, [model_reply(understand()),
                             model_reply(tool_call(CHECK, question="q", terms=["云帆科技"])),
                             answer("先没去查。")])
    assert b.spy.queries == [] and "用量上限" in planner_inputs(b)
    await turn(b.r, "下周要见一位王总，叫王海峰，好像是做金融的", [
        model_reply(understand(people=["王海峰"])),
        model_reply(tool_call(CHECK, question="王海峰做什么", terms=["王海峰 金融"])),
        answer("好。")])
    assert b.spy.queries == [] and b.r.w.notifier.sent == []
    reasons = [e.payload["reason"] for e in await b.events("steward.InquiryShelved")]
    assert reasons == ["budget", "budget"]


async def test_private_terms_never_leave() -> None:
    """「他太太刚做完手术，帮我查查他们公司」：搜索词里的私事删掉。"""
    b = turn_world(results={"公司": [U1]}, pages={U1: page(U1, "公司近况|稳")})
    await add_person(b, "王海峰")
    await turn(b.r, "周五见王海峰，他太太刚做完手术，帮我查查他们公司最近怎么样", [
        model_reply(understand(people=["王海峰"])),
        model_reply(tool_call(CHECK, question="王海峰的公司近况", subject="王海峰",
                              terms=["王海峰 太太 手术 公司 新闻"])),
        answer("查到一条，待核实。")])
    assert b.spy.queries == ["王海峰 公司 新闻"]
    assert not any(w in q for q in b.spy.queries for w in ("太太", "手术"))


async def test_research_dispatch_and_findings() -> None:
    """inquiry_research：JobSpec.tools 是两样联网工具、交代已清洗、带委托；回来读 findings.json。"""
    b = turn_world()
    await add_person(b, "老陈")
    await turn(b.r, "帮我查查盛岳资本的背景，周三前给我", [
        model_reply(understand(is_commission=True)),
        model_reply(tool_call(RESEARCH, question="盛岳资本背景", subject="盛岳资本",
                              brief="查盛岳资本的工商、融资和老陈的情况")),
        answer("派人去查了。")])
    spec = await b.r.w.workshop._specs.get(A, "job_1")  # type: ignore[attr-defined]
    assert spec is not None, "没派工"
    assert spec.tools == ("web_search", "web_read") and spec.commission_id
    assert "老陈" not in spec.brief
    rows = await b.inquiries()
    assert rows[0]["state"] == "open" or rows[0]["state"] == "running"
    doc = {"version": 1, "question": "盛岳资本背景", "not_found": ["诉讼"], "findings": [
        {"statement": "注册资本一亿", "value_key": "1亿", "url": U1, "host": "www.qcc.com",
         "title": "企查查", "fetched_at": "2026-12-04T10:00:00+08:00", "trust": "external"},
        {"statement": "注册资本 1 亿元", "value_key": "1亿", "url": U2, "host": "news.sina.com.cn",
         "title": "新浪", "fetched_at": "2026-12-04T10:00:00+08:00", "trust": "external"}]}
    aid = await b.artifacts.put(b.r, "findings.json", json.dumps(doc).encode())
    job = (await b.r.w.storage.documents.query(A, "steward.inquiry")).items[0].body["job_id"]  # type: ignore[attr-defined]
    await emit(b.r, A, "workshop.JobAccepted", {"job_id": job, "artifact_ids": [aid],
                                                "checks_passed": []})
    rows = await b.inquiries()
    assert rows[0]["state"] == "resolved" and rows[0]["agreeing_sources"] == 2
    assert len(b.memory.records) == 2


async def test_research_not_offered_without_commission() -> None:
    """本轮没有委托：不给 inquiry_research。"""
    b = turn_world()
    await turn(b.r, YUNFAN, [model_reply(understand()), answer("好")])
    assert RESEARCH not in tool_names(b, 1) and CHECK in tool_names(b, 1)


class _Turn:
    """``TurnHandle`` 的假件：只看染没染、到没到点。"""

    def __init__(self, *, tainted: bool = False, scheduled: bool = False) -> None:
        """染了外来或到点的一轮。"""
        self.tainted = tainted
        self.scheduled = scheduled
        self.commission_id = None

    def recall(self, key: str) -> str | None:
        """判定是「主人要查、现在」。"""
        return json.dumps({"kind": "owner_asked", "urgency": "now", "subject": "x",
                           "watch": False, "rule": 5})


def _ext() -> Any:
    """独立的扩展（世界不参与）。"""
    r = rig()
    return make_extension(r, SpySearch(), FakeWebReader({}), PageModel(), InquirySection())[0]


def test_no_tools_when_tainted_or_scheduled() -> None:
    """染了外来内容、到点的一轮不给工具。"""
    ext = _ext()
    assert ext.planner_tools(_Turn(tainted=True)) == []
    assert ext.planner_tools(_Turn(scheduled=True)) == []
    assert [t.name for t in ext.planner_tools(_Turn())] == [CHECK]


class _Eager:
    """契约用：不经判定也给 ``inquiry_check``（契约的一轮没有领会），其余照真扩展。"""

    def __init__(self) -> None:
        """包一个真扩展。"""
        self._ext = _ext()
        self.name = self._ext.name

    def rules(self) -> str:
        """同真扩展。"""
        return str(self._ext.rules())

    def planner_tools(self, turn: TurnHandle) -> list[PlannerTool]:
        """总给 ``inquiry_check``。"""
        return [PlannerTool(CHECK, "查一面", CheckArgs)]

    async def handle(self, turn: TurnHandle, tool: str, arguments: Any) -> str:
        """同真扩展（没有判定时交回「不该到外面查」）。"""
        return str(await self._ext.handle(turn, tool, arguments))

    async def context(self, scope: Any, owner_text: str) -> Any:
        """同真扩展。"""
        return await self._ext.context(scope, owner_text)

    async def on_intent(self, turn: TurnHandle, intent: Any) -> str | None:
        """同真扩展。"""
        out: str | None = await self._ext.on_intent(turn, intent)
        return out


class TestInquiryExtensionContract(StewardExtensionContract):
    """真扩展过管家扩展点契约。"""

    segment: ClassVar[str] = "inquiry"

    def make_extension(self) -> StewardExtension:
        """不经判定也给工具的包装（契约的一轮没有领会）。"""
        return _Eager()  # type: ignore[return-value]

    def register(self, composer: Composer) -> None:
        """组合模块登记扩展的那一步。"""
        add_extension(composer)

    def sample_call(self) -> tuple[str, dict[str, Any]]:
        """查一面。"""
        return CHECK, {"question": "云帆科技靠谱吗", "terms": ["云帆科技"]}


def test_a5_only_scrubbed_search_holds_web_search() -> None:
    """A5 的结构保证：本线只有 ``search.py`` 持有 ``WebSearch``，别处出网都经 ``ScrubbedSearch``。"""
    from pathlib import Path

    root = Path(__file__).resolve().parents[4] / "server/contexts/steward/inquiry"
    holders = sorted(p.relative_to(root).as_posix() for p in root.rglob("*.py")
                     if "WebSearch" in p.read_text(encoding="utf-8").replace("ScrubbedSearch", ""))
    assert holders == ["application/search.py"]


async def test_watch_via_catalog_needs_this_turns_permit() -> None:
    """经命令目录开「盯着」要凭本轮代码判过的许可：主人说要盯着的那一轮行，闲聊一句之后不行（安全评审 B1）。"""
    import pytest

    from server.contexts.steward.inquiry.adapters.permits import current
    from server.kernel.errors import InvalidRequestError
    from server.kernel.gate.ports import Origin
    from server.kernel.scope import Actor

    b = turn_world()
    butler = A.as_actor(Actor("butler", "butler"))
    watch = {"question": "机票", "kind": "watch", "terms": ["成都 机票 陈静"]}
    await add_person(b, "陈静")
    await turn(b.r, "月底回成都的机票帮我盯着点", [model_reply(understand()), answer("好")])
    permit = await current(b.r.w.storage.documents, A, b.r.w.clock.now)
    assert permit is not None and permit.watch

    async def open_watch(key: str) -> Any:
        """像命令目录那样派（幂等键以那一轮的消息 id 开头）。"""
        return await b.r.w.bus.dispatch(butler, "inquiry.open", watch, labels=(OWNER_LABEL,),
                                        origin=Origin.BUTLER_DRAFTED, idempotency_key=key)

    with pytest.raises(InvalidRequestError, match="不该到外面查"):
        await open_watch("grant:sched_1:inquiry.open:x")  # 到点的一轮借不到
    assert (await open_watch(f"{permit.message_id}:inquiry.open:x")).ok
    await turn(b.r, "今天天气不错，心情很好", [model_reply(understand()), answer("是啊。")])
    with pytest.raises(InvalidRequestError, match="不该到外面查"):
        await open_watch(f"{permit.message_id}:inquiry.open:y")
    page = await b.r.w.storage.documents.query(A, "steward.inquiry")  # type: ignore[attr-defined]
    assert [d.body["terms"] for d in page.items] == [["成都 机票"]]


async def test_model_failure_marks_failed_not_stuck() -> None:
    """抽取时模型没配：照常往外抛（这一轮由管家照实说没配模型），这件记成 failed，不永远停在 running
    （全分支评审 1）。"""
    b = turn_world(results={"云帆科技": [U1]}, pages={U1: page(U1, "BOOM")})
    out = await turn(b.r, YUNFAN, [
        model_reply(understand()),
        model_reply(tool_call(CHECK, question="q", subject="云帆科技", terms=["云帆科技"])),
        answer("好")])
    assert "模型" in out.reply.text
    assert [r["state"] for r in await b.inquiries()] == ["failed"]
