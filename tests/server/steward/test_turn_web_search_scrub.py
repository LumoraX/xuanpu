"""管家自带的 ``web_search``（第一版 L8）出网前走 N4 同一个 ``scrub``（C1 收口，N4 遗留 C12）。

清洗依据与 N4 同一个来源（``PolicySource``）：记忆里认识的人与别名、领会出的人名、主人自己的名字、
记忆里私事断言的值；另删联系方式与私事词。主人这句话里说过的照留；清洗后空了不搜；清洗依据取不全
不搜，本轮记「到外面不可用」。
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from server.contexts.memory.api import AssertionDraft, Entity
from server.contexts.steward.application.planner import READ_EXTERNAL, WEB_SEARCH
from server.contexts.steward.inquiry.application.search import ScrubIncomplete
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL
from tests.fakes.models import reply
from tests.fakes.sources import FakeWebSearch
from tests.server.steward.harness import model_reply, tool_call
from tests.server.steward.turn_rig import A, Rig, answer, rig, turn, understand

if TYPE_CHECKING:
    from collections.abc import Sequence

    from server.contexts.steward.domain.search_terms import ScrubPolicy
    from server.kernel.scope import Scope

OUTSIDE = "这件事我没法到外面查"


def _searching(r: Rig) -> FakeWebSearch:
    """给这套管家线接上假搜索。"""
    web = FakeWebSearch({}, clock=r.w.clock)
    r.search = web
    return web


async def _search_once(r: Rig, owner: str, query: str, *, people: Sequence[str] = ()) -> str:
    """主人说一句要查的话，规划模型给出 ``query``；交回回复全文。"""
    out = await turn(r, owner, [
        model_reply(understand(literal=owner, needs_outside="owner_asked", people=list(people))),
        model_reply(tool_call(WEB_SEARCH, query=query)),
        answer("查了。"),
    ])
    return out.reply.text


async def test_contact_details_not_sent() -> None:
    """规划模型把手机号、邮箱写进搜索词：出网前删掉，其余照搜。"""
    r = rig()
    web = _searching(r)
    await _search_once(r, "查一下云帆科技在哪", "云帆科技 13812345678 chen@example.com 地址")
    assert [q for _, q, _ in web.queries] == ["云帆科技 地址"]
    assert web.labels == [(OWNER_LABEL,)]


async def test_private_words_and_values_not_sent() -> None:
    """私事词与记忆里的私事值（住址）不出网；主人原话没提的熟人名字照旧删。"""
    r = rig()
    web = _searching(r)
    await r.w.memory.add_entity(A, Entity("ent_1", "person", "陈静", ("小陈",), OWNER_LABEL))
    await r.w.memory.record(A, AssertionDraft(
        subject="ent_1", predicate="contact.address", value="望京花园",
        provenance="owner_said", source_kind="chat", source_ref="msg://0", label=OWNER_LABEL))
    await _search_once(r, "查一下望京附近的川菜馆", "小陈 离婚 望京花园 望京 川菜馆")
    assert [q for _, q, _ in web.queries] == ["望京 川菜馆"]


async def test_owner_name_not_sent_unless_said() -> None:
    """主人自己的名字不随搜索词出网（主人这句话里没提时）。"""
    r = rig()
    r.w.profiles.set("own_a", display_name="林晓")
    web = _searching(r)
    await _search_once(r, "查一下明天上海的天气", "林晓 明天 上海 天气")
    assert [q for _, q, _ in web.queries] == ["明天 上海 天气"]


async def test_what_owner_said_is_kept() -> None:
    """主人这句话里说过的号码与私事词照留（是主人就要查这个）。"""
    r = rig()
    web = _searching(r)
    await _search_once(r, "帮我查一下 13812345678 是哪里的号", "13812345678 归属地")
    await _search_once(r, "帮我查查离婚冷静期多久", "离婚 冷静期")
    assert [q for _, q, _ in web.queries] == ["13812345678 归属地", "离婚 冷静期"]


async def test_scrubbed_to_nothing_does_not_search() -> None:
    """清洗后空了不搜。"""
    r = rig()
    web = _searching(r)
    await r.w.memory.add_entity(A, Entity("ent_1", "person", "王五", (), OWNER_LABEL))
    await _search_once(r, "查一下他的情况", "王五 13812345678")
    assert web.queries == []


class _Incomplete:
    """清洗依据取不全的替身。"""

    async def policy(self, scope: Scope, owner_text: str,
                     extra_people: Sequence[str] = ()) -> ScrubPolicy:
        """一律取不全。"""
        raise ScrubIncomplete("记忆太多，清洗依据取不全，这次不到外面查")


async def test_incomplete_policy_does_not_search() -> None:
    """清洗依据取不全：这次不出网，回复照实说没法到外面查。"""
    r = rig(policies=_Incomplete())
    web = _searching(r)
    text = await _search_once(r, "查一下X公司去年的营收", "X公司 营收")
    assert web.queries == []
    assert OUTSIDE in text


async def test_external_value_is_scrubbed_after_resolve() -> None:
    """搜索词用到外来值（``$ext``）：换回原值后再清洗，外来值里的熟人名与号码同样不出网。"""
    r = rig()
    web = _searching(r)
    await r.w.memory.add_entity(A, Entity("ent_1", "person", "王五", (), OWNER_LABEL))
    await r.w.memory.record(A, AssertionDraft(
        subject="self", predicate="pref.vendor", value="XCorp", provenance="pending",
        source_kind="mail", source_ref="mail://1", label=EXTERNAL_LABEL))
    await turn(r, "X公司", [
        model_reply(understand(needs_outside="owner_asked")),
        model_reply(tool_call(READ_EXTERNAL, handle="ext:1", question="联系人是谁")),
        reply(json.dumps({"facts": [{"subject": "X公司", "subject_kind": "organization",
                                     "predicate": "联系人",
                                     "value": "XCorp 王五 13812345678"}]}, ensure_ascii=False)),
        model_reply(tool_call(WEB_SEARCH, query={"$ext": "ext:1.facts.0.value"})),
        answer("搜了。"),
    ])
    assert [q for _, q, _ in web.queries] == ["XCorp"]


async def test_intent_people_not_said_are_removed() -> None:
    """领会出的人名不在原话里、也不在记忆里，照样算认识的人删掉。"""
    r = rig()
    web = _searching(r)
    await _search_once(r, "查一下他公司去年的营收", "赵六 公司 营收", people=["赵六"])
    assert [q for _, q, _ in web.queries] == ["公司 营收"]


class _Broken:
    """清洗依据取的时候出别的错。"""

    async def policy(self, scope: Scope, owner_text: str,
                     extra_people: Sequence[str] = ()) -> ScrubPolicy:
        """记忆那一头坏了。"""
        raise RuntimeError("记忆读不了")


async def test_other_policy_errors_do_not_search() -> None:
    """清洗依据取的时候出别的错：往外抛，一次都不出网。"""
    r = rig(policies=_Broken())
    web = _searching(r)
    with pytest.raises(RuntimeError):
        await _search_once(r, "查一下X公司去年的营收", "X公司 营收")
    assert web.queries == []
