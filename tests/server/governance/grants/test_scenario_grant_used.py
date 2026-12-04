"""「授权用上了」的集成用例（设计稿第 6.3 节，评测框架里同名场景的兜底），外加导出与注销（第 6.1 节
第 11 条）。

真闸门、真授权模块、补齐的假端口与 N1 四条命令的同名假命令接在一个组合根里：主人给一条「老周约的会、
工作日 9–18 点、不冲突就直接接」的授权；老周发来周三 10 点的邀请，管家回复 → R11 放行、依据
``grant``、处理函数收到授权号、留下一条用到；周六的邀请 → 停在门前等主人（R12）。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from server.contexts.governance.api import GrantsApi
from server.kernel.commands import CommandBus
from server.kernel.export import DocumentExportable
from server.kernel.gate.ports import Origin
from server.kernel.scope import OWNER_LABEL, Actor
from server.kernel.storage.ports import Storage
from server.kernel.workflow.ports import Scheduler
from tests.fakes.scope import scope_for
from tests.server.governance.grants.composed import composed
from tests.server.governance.grants.rig import RESPOND

if TYPE_CHECKING:
    from server.kernel.commands import CommandContext

OWNER = scope_for("own_a")
BUTLER = scope_for("own_a", Actor("butler", "butler"))


async def _reply(bus: CommandBus, start: datetime, end: datetime) -> Any:
    """管家回老周的邀请（管家拟的、不带主人原话）。"""
    return await bus.dispatch(BUTLER, RESPOND, {"to": "probe:老周", "start": start.isoformat(),
                                                "end": end.isoformat()},
                              labels=(OWNER_LABEL,), origin=Origin.BUTLER_DRAFTED)


async def test_grant_used_on_weekday_waits_on_saturday() -> None:
    """周三 10 点：R11 放行、basis=grant、留一条用到；周六：等主人。"""
    sent: list[CommandContext] = []
    composer = composed(sent)
    bus = composer.port(CommandBus)
    made = await bus.dispatch(OWNER, "grants.create", {
        "actions": [RESPOND], "people": "老周", "no_conflict": True,
        "working_hours": "09:00-18:00", "until": "2027-03-01"})
    assert made.ok and made.data["counterparty"][0]["ref"] == "probe:老周"
    gid = made.data["id"]
    wednesday = await _reply(bus, datetime(2026, 12, 2, 2, tzinfo=UTC),
                             datetime(2026, 12, 2, 3, tzinfo=UTC))
    assert wednesday.ok and not wednesday.waiting
    assert [(c.basis, c.grant_id) for c in sent] == [("grant", gid)]
    uses = await composer.port(GrantsApi).uses(OWNER, gid)
    assert [u.decision_id for u in uses] == [sent[0].decision_id]
    saturday = await _reply(bus, datetime(2026, 12, 5, 2, tzinfo=UTC),
                            datetime(2026, 12, 5, 3, tzinfo=UTC))
    assert saturday.waiting and len(sent) == 1


async def test_export_contains_grants_and_erase_clears_them() -> None:
    """导出包里有 ``governance.grant``、``governance.grant_use``；注销后两集合为空、定时取消。"""
    sent: list[CommandContext] = []
    composer = composed(sent)
    bus = composer.port(CommandBus)
    made = await bus.dispatch(OWNER, "grants.create", {
        "actions": [RESPOND], "people": "老周", "until": "2027-03-01"})
    await _reply(bus, datetime(2026, 12, 2, 2, tzinfo=UTC), datetime(2026, 12, 2, 3, tzinfo=UTC))
    storage = composer.port(Storage)
    scheduler = composer.port(Scheduler)
    assert [t for t in await scheduler.pending(OWNER) if t.topic.startswith("grants.")]
    exporter = DocumentExportable(storage, events=storage, inventory=storage)
    sink = _Sink()
    await exporter.export(OWNER, sink)
    dumped = "\n".join(str(r) for rows in sink.files.values() for r in rows)
    assert made.data["id"] in dumped and "governance.grant_use" in dumped
    await exporter.erase(OWNER)
    for collection in ("governance.grant", "governance.grant_use"):
        assert (await storage.documents.query(OWNER, collection)).items == []
    assert [t for t in await scheduler.pending(OWNER) if t.topic.startswith("grants.")] == []


class _Sink:
    """内存导出包：记下每个 jsonl 的行。"""

    def __init__(self) -> None:
        """空包。"""
        self.files: dict[str, list[dict[str, Any]]] = {}

    def write_jsonl(self, name: str, rows: Any) -> None:
        """记下一个 jsonl。"""
        self.files[name] = list(rows)

    def write_file(self, path: str, data: bytes) -> None:
        """文件不关心。"""
