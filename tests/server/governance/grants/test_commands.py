"""长期授权的六条命令与两条查询（设计稿第 4 节、第 6.1 节第 2、5 条）：经第二版命令总线跑。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

import pytest

from server.contexts.governance.grants.application.commands import (
    GrantCommands,
    command_specs,
    query_specs,
)
from server.kernel.commands import CommandContext, InMemoryCommandBus
from server.kernel.commands_deferred import DocumentDeferredStore
from server.kernel.errors import PermissionDeniedError
from server.kernel.gate.ports import Origin
from server.kernel.gate.seal import SealKey
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL
from tests.fakes.gate import FakeUndo, TableGate
from tests.fakes.models import FakeBudget
from tests.fakes.outbound import FakeContact, FakeOutboundDirectory
from tests.server.governance.grants.rig import BUTLER, T0, A, GrantsRig, make_rig

CONTACTS = [FakeContact("老周"), FakeContact("老张"), FakeContact("老张")]
"""fake.contact:1 是老周；两个老张认不准。"""


@dataclass
class Bench:
    """总线、撤回登记处、命令处理函数与授权装配。"""

    rig: GrantsRig
    bus: InMemoryCommandBus
    undo: FakeUndo
    commands: GrantCommands

    async def owner(self, name: str, payload: dict[str, Any]) -> Any:
        """主人本人派一条命令。"""
        return await self.bus.dispatch(A, name, payload)

    async def butler(self, name: str, payload: dict[str, Any], *,
                     labels: tuple[Any, ...] = (OWNER_LABEL,)) -> Any:
        """管家派一条命令（管家拟的）。"""
        return await self.bus.dispatch(BUTLER, name, payload, labels=labels,
                                       origin=Origin.BUTLER_DRAFTED)


def bench() -> Bench:
    """造一套。"""
    rig = make_rig()
    now = lambda: rig.clock.now  # noqa: E731
    key = SealKey()
    gate = TableGate(FakeBudget(), table="v2", clock=now, seal_key=key)
    store = DocumentDeferredStore(lambda: rig.storage, clock=now)
    bus = InMemoryCommandBus(gate, deferred=store, clock=now, seal_key=key, v2=True,
                             blobs=lambda: rig.storage.blobs)
    undo = FakeUndo(rig.clock, bus)
    directory = FakeOutboundDirectory(CONTACTS)
    commands = GrantCommands(service=lambda: rig.service, directory=lambda: directory,
                             undo=lambda: undo, clock=now)
    for spec in command_specs(commands):
        bus.register(spec)
    for query in query_specs(lambda: rig.service):
        bus.register_query(query)
    return Bench(rig, bus, undo, commands)


ACCEPT_ZHOU = {"actions": ["outbound.respond_invite"], "people": "老周", "no_conflict": True,
               "working_hours": "09:00-18:00"}


async def test_create_active_and_undo_revokes() -> None:
    """主人手动给一条即刻生效；撤回即收回；到期是本地那天 23:59:59。"""
    b = bench()
    result = await b.owner("grants.create", {**ACCEPT_ZHOU, "until": "2027-03-01"})
    assert result.ok and result.undo is not None
    view = result.data
    assert view["state"] == "active" and view["until"] == "2027-03-01T15:59:59+00:00"
    assert view["counterparty"] == [{"kind": "contact", "ref": "fake.contact:1", "label": "老周"}]
    assert [c["kind"] for c in view["conditions"]] == ["no_conflict", "working_hours"]
    undone = await b.undo.undo(A, result.undo.undo_id)
    assert undone.ok
    listed = await b.bus.query(A, "grants.list", {"state": "all"})
    assert [g["state"] for g in listed["grants"]] == ["revoked"]


async def test_propose_defaults_90_days_and_summary_generated() -> None:
    """管家复述：不填到期得现在加 90 天那天的本地 23:59:59；传入的复述被忽略；撤回即作废。"""
    b = bench()
    result = await b.butler("grants.propose", {**ACCEPT_ZHOU, "summary": "随便都行",
                                               "source_message_id": "msg_9"})
    assert result.ok and result.data["state"] == "proposed"
    assert result.data["until"] == "2027-03-01T15:59:59+00:00"
    assert result.data["summary"] != "随便都行" and "老周" in result.data["summary"]
    assert result.undo is not None
    await b.undo.undo(A, result.undo.undo_id)
    assert (await b.bus.query(A, "grants.list", {}))["grants"] == []


async def test_until_365_boundary() -> None:
    """``now+366 天`` 抛错；``now+365 天`` 那天过（当天到期，不超过一年）。"""
    b = bench()
    far = (T0 + timedelta(days=366)).date().isoformat()
    with pytest.raises(Exception, match="until"):
        await b.owner("grants.create", {**ACCEPT_ZHOU, "until": far})
    edge = (T0 + timedelta(days=365)).date().isoformat()
    ok = await b.owner("grants.create", {**ACCEPT_ZHOU, "until": edge})
    assert ok.data["until"] == (T0 + timedelta(days=365)).isoformat()


async def test_people_must_resolve_exactly_one() -> None:
    """两个老张认不准、认不出的人、谁都没写，都不建。"""
    b = bench()
    for people in ("老张", "老王", ""):
        with pytest.raises(Exception, match="people"):
            await b.owner("grants.create", {**ACCEPT_ZHOU, "people": people,
                                            "until": "2027-01-01"})
    assert (await b.bus.query(A, "grants.list", {}))["grants"] == []


async def test_mixed_effects_and_schedule_only_outward() -> None:
    """回邀请与发信不能写在一条里；时间表只给对外的。"""
    b = bench()
    with pytest.raises(Exception, match="分两条"):
        await b.owner("grants.create", {"actions": ["outbound.respond_invite",
                                                    "outbound.send_mail"],
                                        "people": "老周", "until": "2027-01-01"})
    weekly = {"schedule_kind": "weekly", "schedule_day": 1, "schedule_at": "09:00",
              "schedule_brief": "把上周小结发给合伙人"}
    with pytest.raises(Exception, match="schedule"):
        await b.owner("grants.create", {**ACCEPT_ZHOU, **weekly, "until": "2027-01-01"})
    ok = await b.owner("grants.create", {"actions": ["outbound.send_mail"], "people": "老周",
                                         **weekly, "until": "2027-01-01"})
    assert ok.data["schedule"]["kind"] == "weekly"
    assert [c["kind"] for c in ok.data["conditions"]] == ["max_per_week"]


async def test_owner_only_handlers_refuse_butler() -> None:
    """管家执行者直接调确认、收回、延期、作废、手动建：处理函数抛 ``PermissionDeniedError``。"""
    b = bench()
    proposed = await b.butler("grants.propose", ACCEPT_ZHOU)
    gid = proposed.data["id"]
    ctx = CommandContext(labels=(OWNER_LABEL,), origin=Origin.BUTLER_DRAFTED,
                         decision_id="dec_x", idempotency_key=None)
    from server.contexts.governance.grants.forms import ExtendInput, GrantInput, GrantTarget

    target = GrantTarget(grant_id=gid)
    for call in (b.commands.confirm(BUTLER, target, ctx), b.commands.revoke(BUTLER, target, ctx),
                 b.commands.discard_proposal(BUTLER, target, ctx),
                 b.commands.extend(BUTLER, ExtendInput(grant_id=gid, until=date(2027, 1, 1)),
                                   ctx),
                 b.commands.create(BUTLER, GrantInput.model_validate(
                     {**ACCEPT_ZHOU, "until": "2027-01-01"}), ctx)):
        with pytest.raises(PermissionDeniedError):
            await call


async def test_owner_confirm_extend_revoke_flow() -> None:
    """主人确认 → 一条 ``GrantConfirmed``；延期、收回各一条事件；作废只改提议。"""
    b = bench()
    gid = (await b.butler("grants.propose", ACCEPT_ZHOU)).data["id"]
    confirmed = await b.owner("grants.confirm", {"grant_id": gid})
    assert confirmed.data["state"] == "active"
    assert len(await b.rig.events("governance.GrantConfirmed")) == 1
    extended = await b.owner("grants.extend", {"grant_id": gid, "until": "2027-02-01"})
    assert extended.data["until"] == "2027-02-01T15:59:59+00:00"
    revoked = await b.owner("grants.revoke", {"grant_id": gid})
    assert revoked.data["state"] == "revoked" and revoked.data["revoked_at"]
    with pytest.raises(Exception, match="不能"):
        await b.owner("grants.discard_proposal", {"grant_id": gid})


async def test_tainted_propose_refused() -> None:
    """本轮染了外来内容的提议：闸门 R1 先拒（碰授权），处理函数不会被调。"""
    b = bench()
    result = await b.butler("grants.propose", ACCEPT_ZHOU, labels=(OWNER_LABEL, EXTERNAL_LABEL))
    assert not result.ok
    assert (await b.bus.query(A, "grants.list", {}))["grants"] == []


async def test_uses_query_and_list_one() -> None:
    """``grants.uses`` 空列表；``grants.list`` 带号只取一条，不认识的号 404。"""
    b = bench()
    gid = (await b.owner("grants.create", {**ACCEPT_ZHOU, "until": "2027-01-01"})).data["id"]
    assert (await b.bus.query(A, "grants.uses", {"grant_id": gid}))["uses"] == []
    one = await b.bus.query(A, "grants.list", {"grant_id": gid})
    assert [g["id"] for g in one["grants"]] == [gid]
    from server.contexts.governance.api import GrantNotFound

    with pytest.raises(GrantNotFound):
        await b.bus.query(A, "grants.list", {"grant_id": "grt_nope"})


@pytest.mark.parametrize("command", ["grants.confirm", "grants.revoke", "grants.extend",
                                     "grants.discard_proposal", "grants.create",
                                     "grants.propose"])
def test_butler_deny_list_blocks_grants(command: str) -> None:
    """拒绝清单的 ``grants.`` 前缀：放进管家的命令目录在配置加载时就拒（第一道）。"""
    from pydantic import ValidationError

    from server.kernel.config_sections.steward import StewardSection

    with pytest.raises(ValidationError, match=command):
        StewardSection(butler_commands=(command,))


def test_forms_in_grants_section() -> None:
    """六条命令都有表单、在「更多」的长期授权一栏、主人地盘、碰授权。"""
    b = bench()
    specs = command_specs(b.commands)
    assert sorted(s.name for s in specs) == sorted([
        "grants.create", "grants.confirm", "grants.revoke", "grants.extend", "grants.propose",
        "grants.discard_proposal"])
    for s in specs:
        assert s.form.section == "grants" and s.touches == frozenset({"grant"})
        assert s.effect.value == "owner_domain"
