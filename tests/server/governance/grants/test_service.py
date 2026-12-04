"""``GrantsService`` 在契约之外的规则（设计稿第 6.1 节第 2–4、6 条）。"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from typing import Any, cast

import pytest

from server.contexts.governance.api import GrantInvalid, GrantScope
from server.contexts.governance.grants.domain.model import GrantLimits
from server.kernel.gate.ports import Origin
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL
from tests.server.governance.grants.rig import (
    BUTLER,
    FREE,
    HOURS,
    LI,
    MAIL,
    T0,
    ZHOU,
    A,
    at,
    draft,
    make_rig,
    request,
)

WEEKDAY_10 = (at(2, 2), at(2, 3))
"""上海周三 10:00–11:00。"""


async def _active(rig: Any, d: Any) -> Any:
    """提出并确认。"""
    g = await rig.service.propose(BUTLER, d)
    return await rig.service.confirm(A, g.id)


async def test_tainted_never_matches() -> None:
    """带外来标签或外来派生的请求：对象、条件都中也交回 None。"""
    rig = make_rig()
    await _active(rig, draft())
    assert await rig.service.match(request(), now=T0) is not None
    assert await rig.service.match(request(labels=(OWNER_LABEL, EXTERNAL_LABEL)), now=T0) is None
    assert await rig.service.match(request(origin=Origin.EXTERNAL_DERIVED), now=T0) is None


async def test_money_action_invalid() -> None:
    """``actions`` 含动钱的命令（不在 OC 目录里）抛错；效应写 money 构造不出。"""
    rig = make_rig()
    with pytest.raises(GrantInvalid):
        await rig.service.propose(BUTLER, draft(actions=("finance.pay",)))
    with pytest.raises(GrantInvalid):
        replace(draft().scope, effect=cast("Any", "money"))


async def test_effect_must_match_action() -> None:
    """授权效应与动作的效应要一致：发邮件不能挂在「承诺」的授权里。"""
    rig = make_rig()
    with pytest.raises(GrantInvalid, match="效应"):
        await rig.service.propose(BUTLER, draft(actions=(MAIL,)))
    g = await rig.service.propose(BUTLER, draft(effect="outward", actions=(MAIL,)))
    assert g.scope.effect == "outward"


async def test_until_max_365() -> None:
    """``now+366 天`` 抛错；``now+365 天`` 过。"""
    rig = make_rig()
    with pytest.raises(GrantInvalid):
        await rig.service.propose(BUTLER, draft(until=T0 + timedelta(days=366)))
    g = await rig.service.propose(BUTLER, draft(until=T0 + timedelta(days=365)))
    assert g.scope.until == T0 + timedelta(days=365)


async def test_extend_capped_365_from_now() -> None:
    """延期从延期那天算至多 365 天；过了 100 天再延，能延到那天加 365。"""
    rig = make_rig()
    g = await _active(rig, draft(until=T0 + timedelta(days=200)))
    await rig.advance_to(T0 + timedelta(days=100))
    later = rig.now + timedelta(days=365)
    with pytest.raises(GrantInvalid):
        await rig.service.extend(A, g.id, later + timedelta(seconds=1))
    longer = await rig.service.extend(A, g.id, later)
    assert longer.scope.until == later and longer.state == "active"


async def test_summary_generated_not_taken() -> None:
    """传入的复述被忽略：存下的是生成的，≤120 字，含对象、动作、到期日。"""
    rig = make_rig()
    g = await rig.service.propose(BUTLER, draft(conditions=(HOURS, FREE), summary="随便什么都行"))
    assert g.summary != "随便什么都行" and len(g.summary) <= 120
    for part in ("老周", "回复会议邀请", "不和已有日程冲突", "2026-12-31"):
        assert part in g.summary


async def test_window_conditions_need_window_actions() -> None:
    """发邮件加「工作时间内」抛错。"""
    rig = make_rig()
    with pytest.raises(GrantInvalid, match="working_hours"):
        await rig.service.propose(BUTLER, draft(effect="outward", actions=(MAIL,),
                                                conditions=(HOURS,)))


async def test_too_many() -> None:
    """生效加待确认的超过上限抛 ``too_many``。"""
    rig = make_rig(GrantLimits(max_grants=2))
    await rig.service.propose(BUTLER, draft())
    await rig.service.propose(BUTLER, draft())
    with pytest.raises(GrantInvalid, match="too_many"):
        await rig.service.propose(BUTLER, draft())


async def test_events_in_same_transaction() -> None:
    """提出、确认、延期、收回各一条事件，载荷对得上。"""
    rig = make_rig()
    g = await rig.service.propose(BUTLER, draft())
    await rig.service.confirm(A, g.id)
    await rig.service.extend(A, g.id, T0 + timedelta(days=60))
    await rig.service.revoke(A, g.id)
    types = [e.type for e in await rig.events() if e.type.startswith("governance.Grant")]
    assert types == ["governance.GrantProposed", "governance.GrantConfirmed",
                     "governance.GrantExtended", "governance.GrantRevoked"]
    proposed = (await rig.events("governance.GrantProposed"))[0].payload
    assert proposed["summary"] == g.summary and proposed["actions"] == [g.scope.actions[0]]


async def test_matching_rules() -> None:
    """设计稿 6.1 第 3 条：工作日 10–11 点老周不冲突命中；冲突、周六、跨 18 点、老李、两人一个不中都 None。"""
    rig = make_rig()
    await _active(rig, draft(conditions=(HOURS, FREE)))
    assert await rig.service.match(request(window=WEEKDAY_10), now=T0) is not None
    ev = await rig.agenda.create_event(A, "别的会", at(2, 2, 30), at(2, 3, 30))
    assert await rig.service.match(request(window=WEEKDAY_10), now=T0) is None
    await rig.agenda.update_event(A, ev.id, start=at(9, 2), end=at(9, 3))
    assert await rig.service.match(request(window=(at(5, 2), at(5, 3))), now=T0) is None
    assert await rig.service.match(request(window=(at(2, 9, 30), at(2, 10, 30))), now=T0) is None
    assert await rig.service.match(request(cp=(LI,), window=WEEKDAY_10), now=T0) is None
    assert await rig.service.match(request(cp=(ZHOU, LI), window=WEEKDAY_10), now=T0) is None


async def test_max_per_week_third_use_then_next_monday() -> None:
    """``max_per_week{n:2}``：第 3 次不中，上海下周一 0:00 后又中。"""
    from server.contexts.governance.api import GrantCondition

    rig = make_rig()
    await _active(rig, draft(conditions=(GrantCondition("max_per_week", {"n": "2"}),)))
    for i in range(2):
        m = await rig.service.match(request(), now=rig.now)
        assert m is not None
        async with rig.storage.unit_of_work(BUTLER) as uow:
            assert await rig.service.mark_used(uow, BUTLER, m, decision_id=f"dec_{i}",
                                               action="outbound.respond_invite",
                                               counterparty_ids=(ZHOU,), now=rig.now)
    assert await rig.service.match(request(), now=rig.now) is None
    await rig.advance_to(at(6, 15, 59, 59))
    assert await rig.service.match(request(), now=rig.now) is None
    await rig.advance_to(at(6, 16))
    assert await rig.service.match(request(), now=rig.now) is not None


async def test_immediate_revoke_expiry_and_extend() -> None:
    """收回后立即 None；过 1 秒即 None；延期过期的一条后又命中。"""
    rig = make_rig()
    g = await _active(rig, draft())
    await rig.service.revoke(A, g.id)
    assert await rig.service.match(request(), now=T0) is None
    short = await _active(rig, draft(until=T0 + timedelta(hours=1)))
    end = T0 + timedelta(hours=1)
    assert await rig.service.match(request(), now=end - timedelta(seconds=1)) is not None
    assert await rig.service.match(request(), now=end + timedelta(seconds=1)) is None
    await rig.advance_to(end + timedelta(seconds=1))
    await rig.service.extend(A, short.id, rig.now + timedelta(days=10))
    assert await rig.service.match(request(), now=rig.now) is not None


async def test_mark_used_idempotent_per_decision() -> None:
    """同一判定号再调 ``mark_used``：仍一条用到、计数 1。"""
    rig = make_rig()
    g = await _active(rig, draft())
    m = await rig.service.match(request(), now=T0)
    assert m is not None
    for _ in range(2):
        async with rig.storage.unit_of_work(BUTLER) as uow:
            assert await rig.service.mark_used(uow, BUTLER, m, decision_id="dec_1",
                                               action="outbound.respond_invite",
                                               counterparty_ids=(ZHOU,), now=T0)
    assert len(await rig.service.uses(A, g.id)) == 1
    assert (await rig.service.record(A, g.id)).uses_count == 1


async def test_discard_only_proposed_owner_only() -> None:
    """作废只许主人、只改提议；作废后读不到。"""
    from server.contexts.governance.api import GrantStateConflict
    from server.kernel.errors import PermissionDeniedError

    rig = make_rig()
    g = await rig.service.propose(BUTLER, draft())
    with pytest.raises(PermissionDeniedError):
        await rig.service.discard(BUTLER, g.id)
    await rig.service.discard(A, g.id)
    assert await rig.service.get(A, g.id) is None
    active = await _active(rig, draft())
    with pytest.raises(GrantStateConflict):
        await rig.service.discard(A, active.id)


async def test_unknown_condition_rejected_and_versionless_match_not_used() -> None:
    """不认识的条件种类拒收；没带版本的命中不记用到。"""
    from server.contexts.governance.api import GrantCondition
    from server.kernel.gate.ports import GrantMatch

    rig = make_rig()
    with pytest.raises(GrantInvalid, match="不认识"):
        await rig.service.propose(BUTLER, draft(conditions=(
            GrantCondition(cast("Any", "important_only"), {}),)))
    g = await _active(rig, draft())
    async with rig.storage.unit_of_work(BUTLER) as uow:
        assert not await rig.service.mark_used(uow, BUTLER, GrantMatch(g.id, g.summary, None),
                                               decision_id="dec_v", action="outbound.respond_invite",
                                               counterparty_ids=(ZHOU,), now=T0)
    assert await rig.service.uses(A, g.id) == []


async def test_extend_expired_proposal_counts_as_confirmed() -> None:
    """作废的提议经延期生效：另发一条 ``GrantConfirmed``。"""
    rig = make_rig()
    g = await rig.service.propose(BUTLER, draft())
    await rig.advance_to(T0 + timedelta(days=7))
    await rig.service.extend(A, g.id, rig.now + timedelta(days=30))
    confirmed = await rig.events("governance.GrantConfirmed")
    assert [e.payload["grant_id"] for e in confirmed] == [g.id]


def test_scope_type_has_no_money() -> None:
    """``GrantScope`` 的效应只有对外与承诺。"""
    with pytest.raises(GrantInvalid):
        GrantScope(effect=cast("Any", "approval"), actions=("x",),
                   counterparty_rules=draft().scope.counterparty_rules, conditions=(),
                   until=T0 + timedelta(days=1))
