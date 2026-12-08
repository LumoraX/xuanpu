"""管家扩展 ``relation_map``（N5 设计稿 5.9、6.1 第 1、3、12 条）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, ClassVar

import anyio
import pytest

from server.composition.relation_map import add_extension
from server.contexts.steward.domain.intent import FactDraft, Intent
from server.contexts.steward.mapping.extension import TOOL, ExploreArgs, RelationMapExtension
from server.kernel.scope import Compartment, Label
from tests.contracts.steward_extension_suite import StewardExtensionContract
from tests.server.memory.relation_map._rig import A, Rig

if TYPE_CHECKING:
    from server.composition import Composer
    from server.contexts.steward.domain.attention import Candidate
    from server.contexts.steward.extensions import StewardExtension
    from server.kernel.connectors.sources import Observation
    from server.kernel.scope import Scope

VERIFIED = Label(Compartment.private(), "verified")


@dataclass
class Turn:
    """只带扩展用到的几样的一轮。"""

    owner_text: str = ""
    scope: Scope = A
    candidates: list[Candidate] = field(default_factory=list)
    external: list[Observation] = field(default_factory=list)

    def add_candidate(self, c: Candidate) -> None:
        """记下候选。"""
        self.candidates.append(c)

    def add_external(self, o: Observation) -> str:
        """记下外来的，交回句柄。"""
        self.external.append(o)
        return f"ext:{len(self.external)}"


def _intent(people: list[str], facts: list[FactDraft] | None = None) -> Intent:
    """领会结果。"""
    return Intent(literal="x", goal="x", confidence=0.9, is_commission=False, people=people,
                  facts=facts or [])


def _ext(r: Rig) -> RelationMapExtension:
    """接在真记忆上的扩展。"""
    return RelationMapExtension(memory=lambda: r.mem, clock=lambda: datetime(2026, 12, 7, tzinfo=UTC))


async def _dinner(r: Rig, *, lawsuit_external: bool = False) -> str:
    """q2 晚饭场景的三条记忆；交回官司那条的 id。"""
    await r.say("周总", "任职", "恒通物流", provenance="verified", label=VERIFIED)
    await r.say("赵总", "任职", "云帆科技", provenance="verified", label=VERIFIED)
    if lawsuit_external:
        a = await r.heard("恒通物流与云帆科技", "关系", "正在打合同官司")
    else:
        a = await r.say("恒通物流与云帆科技", "关系", "正在打合同官司", provenance="verified",
                        label=VERIFIED)
    return a.id


async def test_interest_two_people_one_candidate() -> None:
    """提到周总与赵总：恰好 1 条利害候选，证据是官司那条；只提周总：0 条。"""
    r = Rig()
    lawsuit = await _dinner(r)
    ext = _ext(r)
    turn = Turn()
    text = await ext.on_intent(turn, _intent(["周总", "赵总"]))  # type: ignore[arg-type]
    interests = [c for c in turn.candidates if c.kind == "interest"]
    assert len(interests) == 1 and interests[0].evidence_ref == lawsuit
    assert interests[0].urgency == 0.8 and text is not None and "官司" in text
    alone = Turn()
    await ext.on_intent(alone, _intent(["周总"]))  # type: ignore[arg-type]
    assert [c for c in alone.candidates if c.kind == "interest"] == []


async def test_interest_external_is_candidate_only() -> None:
    """官司那条是外来的：候选照出、标签外部；交给模型的文字里没有它。"""
    r = Rig()
    await _dinner(r, lawsuit_external=True)
    turn = Turn()
    text = await _ext(r).on_intent(turn, _intent(["周总", "赵总"]))  # type: ignore[arg-type]
    (c,) = [c for c in turn.candidates if c.kind == "interest"]
    assert c.label.trust == "external" and "待核实" in c.summary
    assert text is None or "官司" not in text


async def test_context_two_hops_marked_inferred() -> None:
    """「启明资本的王总」：一块「关系版图」，两跳那行标推演，断言 id 都带上。"""
    r = Rig()
    a1 = await r.say("王总", "公司", "启明资本")
    a2 = await r.say("陈姐", "履历", "2019到2023年在启明资本投资部")
    block = await _ext(r).context(A, "下周二见启明资本的王总")
    assert block is not None and block.title == "关系版图"
    assert any("推演" in line and "陈姐" in line for line in block.lines)
    assert {a1.id, a2.id} <= set(block.assertion_ids)
    assert all(lab.trust in ("owner", "verified") for lab in block.labels)
    assert len(block.lines) <= 12 and all(len(x) <= 200 for x in block.lines)


async def test_context_excludes_external() -> None:
    """外来待核实撑起的路不进上下文。"""
    r = Rig()
    await r.say("王总", "公司", "启明资本")
    await r.heard("陈姐", "履历", "听说在启明资本待过")
    block = await _ext(r).context(A, "王总")
    assert block is not None and not any("陈姐" in line for line in block.lines)


async def test_contradiction_candidate_and_wording() -> None:
    """老张两种任职（都是主人说的）：提到老张 → 1 条矛盾候选；主人这次又说第三家 → 一行口径。"""
    r = Rig()
    await r.say("老张", "works_at", "华辰")
    zhang = await r.entity_id("老张")
    await r.say(zhang, "works_at", "宁远")
    turn = Turn()
    text = await _ext(r).on_intent(turn, _intent(  # type: ignore[arg-type]
        ["老张"], [FactDraft(subject="老张", subject_kind="person",
                             predicate="公司", value="启明资本")]))
    (c,) = [c for c in turn.candidates if c.kind == "contradiction"]
    assert c.urgency == 0.6 and "华辰" in c.summary and "宁远" in c.summary
    assert text is not None and "口径" in text and "memory.correct" in text
    quiet = Turn()
    await _ext(r).on_intent(quiet, _intent([]))  # type: ignore[arg-type]
    assert quiet.candidates == []


async def test_explore_handles_external() -> None:
    """规划工具：可信的给文字，外来的只给句柄。"""
    r = Rig()
    await r.say("王总", "公司", "启明资本")
    await r.heard("陈姐", "履历", "听说在启明资本待过")
    turn = Turn()
    out = await _ext(r).handle(turn, TOOL, ExploreArgs(target="启明资本"))  # type: ignore[arg-type]
    assert "王总" in out and "听说" not in out and "ext:1" in out
    assert turn.external and turn.external[0].label.trust == "external"


async def test_context_hard_timeout() -> None:
    """取上下文超过时限抛 ``TimeoutError``（登记表接住，这一轮照常）。"""

    class Slow:
        async def related(self, *a: Any, **k: Any) -> list[Any]:
            await anyio.sleep(1)
            return []

    ext = RelationMapExtension(memory=lambda: Slow(), context_timeout_seconds=0.05)  # type: ignore[arg-type,return-value]
    with pytest.raises(TimeoutError):
        await ext.context(A, "王总")


class TestRelationMapExtensionContract(StewardExtensionContract):
    """真扩展过管家扩展点契约。"""

    segment: ClassVar[str] = "relation_map"

    def make_extension(self) -> StewardExtension:
        """接在一份空的真记忆上。"""
        return _ext(Rig())

    def register(self, composer: Composer) -> None:
        """组合模块登记扩展的那一步。"""
        add_extension(composer)

    def sample_call(self) -> tuple[str, dict[str, Any]]:
        """查一个名字。"""
        return TOOL, {"target": "王总", "hops": 2}


async def test_wording_skips_secret_old_value() -> None:
    """secret 的旧值不进口径提醒的文字（阻塞 1）。"""
    r = Rig()
    secret = Label(Compartment.private(), "owner", "secret")
    await r.say("张三", "birthday", "三月七日", label=secret)
    text = await _ext(r).on_intent(Turn(), _intent(  # type: ignore[arg-type]
        ["张三"], [FactDraft(subject="张三", subject_kind="person",
                             predicate="生日", value="五月一日")]))
    assert text is None or "三月七日" not in text


async def test_interest_label_is_strictest() -> None:
    """利害候选的标签取路上最严的（敏感度也算，应修 6）。"""
    r = Rig()
    private = Label(Compartment.private(), "verified", "private")
    await r.say("周总", "任职", "恒通物流", provenance="verified", label=VERIFIED)
    await r.say("赵总", "任职", "云帆科技", provenance="verified", label=VERIFIED)
    await r.say("恒通物流与云帆科技", "关系", "正在打合同官司", provenance="verified",
                label=private)
    turn = Turn()
    await _ext(r).on_intent(turn, _intent(["周总", "赵总"]))  # type: ignore[arg-type]
    (c,) = [c for c in turn.candidates if c.kind == "interest"]
    assert c.label.sensitivity == "private"
