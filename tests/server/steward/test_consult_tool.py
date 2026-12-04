"""会诊的管家工具 ``consult_artisans`` 与派工带名片上的联网工具（契约稿第 9.3 节；W3-0b 计划 Task 15）。

``research`` 段生效（``TurnRunner(research=True)``）且本轮有委托时才给会诊工具；派工在 ``research``
下把匠人名片上的联网工具填进 ``JobSpec.tools``，关着时 ``()``，与第一版逐字相同。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from server.contexts.steward.application.acting import BUTLER
from server.contexts.steward.application.planner import CONSULT_ARTISANS, DISPATCH_ARTISAN
from server.contexts.steward.domain.messages import ConsultCard
from server.contexts.workshop.api import ArtisanInfo, JobId
from tests.fakes.workshop import RESEARCHER, FakeWorkshop
from tests.server.steward.harness import model_reply, tool_call
from tests.server.steward.turn_rig import A, Rig, answer, rig, turn, understand

if TYPE_CHECKING:
    from server.kernel.models.ports import ModelResponse

WRITER = ArtisanInfo(id="writer", name="写作匠人", specialty="写文章", accepts=("md",),
                     produces=("md",), version="1")
"""只产 md、名片上没有联网工具的匠人。"""


def _rig(*, research: bool) -> Rig:
    """管家线，工坊名册里有写作匠人与调研匠人。"""
    r = rig(research=research)
    r.w.workshop = FakeWorkshop(artisans=(WRITER, RESEARCHER))
    return r


def _names(r: Rig, index: int) -> list[str]:
    """第 ``index`` 次模型调用给的工具名。"""
    return [t["name"] for t in r.w.model.calls[index].request.tools]


def _tool_results(r: Rig, index: int) -> list[str]:
    """第 ``index`` 次模型调用的消息里的工具结果。"""
    return [m["content"] for m in r.w.model.calls[index].request.messages if m["role"] == "tool"]


def _script(*calls: ModelResponse, commission: bool = True) -> list[ModelResponse]:
    """领会（是否开委托）→ 给的调用 → 回复。"""
    return [model_reply(understand(is_commission=commission)), *calls, answer("好。")]


async def test_consult_offered_only_with_research_and_commission() -> None:
    """``research`` 关着、或本轮没有委托：不给会诊工具。"""
    for research, commission in ((False, True), (True, False)):
        r = _rig(research=research)
        await turn(r, "查一下这件事", _script(commission=commission))
        assert CONSULT_ARTISANS not in _names(r, 1)
    r = _rig(research=True)
    await turn(r, "查一下这件事", _script())
    assert CONSULT_ARTISANS in _names(r, 1)


async def test_consult_runs() -> None:
    """开会诊：联网工具取各参与者名片的并集，加一张进行中的会诊卡，委托记一步已派出。"""
    r = _rig(research=True)
    seen: dict[str, Any] = {}
    real = r.w.workshop.consult

    async def consult(scope: Any, spec: Any) -> Any:
        """记下会诊的交代。"""
        seen["scope"], seen["spec"] = scope, spec
        return await real(scope, spec)

    r.w.workshop.consult = consult  # type: ignore[method-assign]
    out = await turn(r, "这个方案靠不靠谱", _script(model_reply(tool_call(
        CONSULT_ARTISANS, question="方案靠不靠谱", artisan_ids=["writer", "researcher"]))))
    spec = seen["spec"]
    assert spec.tools == ("web_search", "web_read")
    assert spec.commission_id == out.commission_ids[0]
    assert spec.artisan_ids == ("writer", "researcher") and spec.question == "方案靠不靠谱"
    assert seen["scope"].actor.kind == "butler"
    card = out.cards[-1]
    assert isinstance(card, ConsultCard) and card.state == "running"
    assert card.artisan_ids == ("writer", "researcher")
    item = await r.w.commission.get(A, out.commission_ids[0])
    assert item is not None and item.state == "dispatched" and item.last_step is not None
    assert item.last_step.kind == "dispatched" and item.last_step.ref == card.consult_id
    assert item.last_step.summary == "请 2 位匠人会诊"


async def test_consult_one_artisan_rejected_by_schema() -> None:
    """只给一位：参数不合模式，工坊没被调。"""
    r = _rig(research=True)
    calls: list[Any] = []
    r.w.workshop.consult = lambda *a: calls.append(a)  # type: ignore[assignment,method-assign,return-value]
    await turn(r, "看看", _script(model_reply(tool_call(
        CONSULT_ARTISANS, question="q", artisan_ids=["writer"]))))
    assert "参数不合模式" in _tool_results(r, 2)[-1]
    assert calls == []


async def test_consult_workshop_value_error_explained() -> None:
    """工坊拒（不认识的匠人）：工具结果说会诊没开成及原因。"""
    r = _rig(research=True)
    await turn(r, "看看", _script(model_reply(tool_call(
        CONSULT_ARTISANS, question="q", artisan_ids=["writer", "nobody"]))))
    assert _tool_results(r, 2)[-1].startswith("会诊没开成：")


async def test_dispatch_tools_v1_empty() -> None:
    """``research`` 关着派工 ``tools == ()``；开着派给调研匠人带名片上的联网工具。"""
    for research, artisan, expected in ((False, "writer", ()),
                                        (True, "researcher", ("web_search", "web_read")),
                                        (True, "writer", ())):
        r = _rig(research=research)
        await turn(r, "写个东西", _script(model_reply(tool_call(
            DISPATCH_ARTISAN, artisan_id=artisan, brief="写一篇"))))
        assert isinstance(r.w.workshop, FakeWorkshop)
        spec = await r.w.workshop.spec_of(A.as_actor(BUTLER), JobId("job_1"))
        assert spec.tools == expected

