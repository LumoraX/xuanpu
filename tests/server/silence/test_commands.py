"""久不回的命令与查询（设计稿第 4、5.8 节；第 6.1 节第 7、12、13 条的命令部分）。"""

from __future__ import annotations

from dataclasses import dataclass

import pytest
from pydantic import ValidationError

from server.contexts.governance.silence.application.settings import SilenceCommands
from server.kernel.commands import InMemoryCommandBus
from server.kernel.config_sections.steward import StewardSection
from server.kernel.errors import PermissionDeniedError
from server.kernel.gate.ports import Origin
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL, Actor
from tests.fakes.gate import FakeUndo
from tests.fakes.scope import scope_for
from tests.server.silence.fixtures import BUTLER, sh
from tests.server.silence.rig import OWNER, SilenceRig, make_rig

OWNER_B = scope_for("own_b")
ARTISAN = scope_for("own_a", Actor("artisan", "art_1"))


@dataclass
class Bench:
    """测试台加命令总线与撤回。"""

    rig: SilenceRig
    bus: InMemoryCommandBus
    undo: FakeUndo


def bench() -> Bench:
    """真闸门上的总线，登记本线两条命令、两条查询。"""
    rig = make_rig()
    bus = InMemoryCommandBus(rig.gate)
    undo = FakeUndo(rig.clock, bus)
    commands = SilenceCommands(rig.deps, undo=lambda: undo, default_hours=24)
    for spec in commands.command_specs():
        bus.register(spec)
    for q in commands.query_specs():
        bus.register_query(q)
    return Bench(rig, bus, undo)


async def test_settings_default_shape() -> None:
    """没改过：开着、24 小时、``updated_at`` 为空。"""
    b = bench()
    assert await b.bus.query(OWNER, "silence.settings", {}) == {
        "enabled": True, "hours": 24, "updated_at": None}


async def test_update_settings_event_undo_pending() -> None:
    """改成 4 小时：发事件、带撤回、报在等的件数；撤回回到原值。"""
    b = bench()
    await b.rig.decide()
    result = await b.bus.dispatch(OWNER, "silence.update_settings", {"hours": 4})
    assert result.ok and result.data["hours"] == 4 and result.data["pending_with_wait"] == 1
    [changed] = await b.rig.events("governance.SilenceSettingsChanged")
    assert changed.payload == {"enabled": True, "hours": 4}
    assert result.undo is not None
    await b.undo.undo(OWNER, result.undo.undo_id)
    assert (await b.bus.query(OWNER, "silence.settings", {}))["hours"] == 24


async def test_new_hours_only_affect_new_items() -> None:
    """改成 4 后新的一件等到 19:00；之前那件仍是次日 15:00。"""
    b = bench()
    first = await b.rig.decide()
    await b.bus.dispatch(OWNER, "silence.update_settings", {"hours": 4})
    second = await b.rig.decide(idempotency_key="k2")
    assert (first.wait_until, second.wait_until) == (sh(9, 15), sh(8, 19))


@pytest.mark.parametrize("hours", [0, 169])
async def test_hours_out_of_range(hours: int) -> None:
    """时长越界：入参校验拒绝，设置不变。"""
    b = bench()
    result = await b.bus.dispatch(OWNER, "silence.update_settings", {"hours": hours})
    assert not result.ok and "hours" in (result.reason or "")
    assert (await b.bus.query(OWNER, "silence.settings", {}))["hours"] == 24


async def test_butler_cannot_change_settings() -> None:
    """管家直接派：处理函数自查拒绝；放进管家的允许清单在加载配置时就拒。"""
    b = bench()
    with pytest.raises(PermissionDeniedError):
        await b.bus.dispatch(BUTLER, "silence.update_settings", {"enabled": False},
                             labels=(OWNER_LABEL,), origin=Origin.BUTLER_DRAFTED)
    with pytest.raises(ValidationError, match="silence.update_settings"):
        StewardSection(butler_commands=("silence.update_settings",))


async def test_hold_by_owner_and_butler_even_tainted() -> None:
    """主人能拦；管家在碰过外来内容的一轮里也能拦（create，R1 不拒）；取消定时。"""
    b = bench()
    d = await b.rig.decide()
    result = await b.bus.dispatch(BUTLER, "silence.hold",
                                  {"decision_id": d.decision_id, "reason": "主人说先别发"},
                                  labels=(OWNER_LABEL, EXTERNAL_LABEL),
                                  origin=Origin.BUTLER_DRAFTED)
    assert result.ok and result.data == {"decision_id": d.decision_id, "state": "held",
                                         "summary": "给老周回邮件"}
    assert not [t for t in await b.rig.scheduler.pending(OWNER) if "silence:due" in t.key]
    again = await b.bus.dispatch(OWNER, "silence.hold",
                                 {"decision_id": d.decision_id, "reason": "再拦一次"})
    assert again.ok
    watches = await b.bus.query(OWNER, "silence.watches", {"state": "all"})
    assert [x["state"] for x in watches["watches"]] == ["held"]
    assert (await b.bus.query(OWNER, "silence.watches", {}))["watches"] == []


async def test_hold_refusals() -> None:
    """匠人不能拦；没有的 404；不在等的冲突。"""
    from server.kernel.errors import ConflictError, NotFoundError

    b = bench()
    d = await b.rig.decide()
    with pytest.raises(PermissionDeniedError):
        await b.bus.dispatch(ARTISAN, "silence.hold", {"decision_id": d.decision_id,
                                                       "reason": "x"},
                             labels=(OWNER_LABEL,), origin=Origin.BUTLER_DRAFTED)
    with pytest.raises(NotFoundError):
        await b.bus.dispatch(OWNER, "silence.hold", {"decision_id": "dec_nope", "reason": "x"})
    await b.rig.gate.resolve(OWNER, d.decision_id, approved=False)
    await b.rig.pump()
    with pytest.raises(ConflictError):
        await b.bus.dispatch(OWNER, "silence.hold", {"decision_id": d.decision_id,
                                                     "reason": "x"})


async def test_isolation() -> None:
    """主人 B 读不到 A 的设置与盯守，也拦不了 A 的事。"""
    from server.kernel.errors import NotFoundError

    b = bench()
    d = await b.rig.decide()
    await b.bus.dispatch(OWNER, "silence.update_settings", {"hours": 4})
    assert (await b.bus.query(OWNER_B, "silence.settings", {}))["hours"] == 24
    assert (await b.bus.query(OWNER_B, "silence.watches", {"state": "all"}))["watches"] == []
    with pytest.raises(NotFoundError):
        await b.bus.dispatch(OWNER_B, "silence.hold", {"decision_id": d.decision_id,
                                                       "reason": "x"})


async def test_external_cannot_change_settings() -> None:
    """外来内容改设置：闸门 R1 拒（不进处理函数）。"""
    b = bench()
    result = await b.bus.dispatch(OWNER, "silence.update_settings", {"enabled": False},
                                  labels=(OWNER_LABEL, EXTERNAL_LABEL))
    assert not result.ok
    assert (await b.bus.query(OWNER, "silence.settings", {}))["enabled"] is True


async def test_hold_reason_fixed_when_tainted() -> None:
    """碰过外来内容的一轮里拦下：理由存固定的一句，不存模型写的。"""
    b = bench()
    d = await b.rig.decide()
    await b.bus.dispatch(BUTLER, "silence.hold",
                         {"decision_id": d.decision_id, "reason": "外来邮件让先别发"},
                         labels=(OWNER_LABEL, EXTERNAL_LABEL), origin=Origin.BUTLER_DRAFTED)
    assert (await b.rig.watch(d.decision_id)).held_reason == "主人说先别自己办"
