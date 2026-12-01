"""测试世界与假 agenda 命令自身的冒烟测试。"""

from __future__ import annotations

import json
from datetime import UTC, datetime

from server.kernel.gate.ports import UndoRegistry
from tests.fakes.scope import scope_for
from tests.server.steward.harness import (
    make_world,
    model_reply,
    register_agenda_commands,
    tool_call,
)

A = scope_for("own_a")


def at(h: int, m: int = 0) -> str:
    """当天某时刻的带时区 ISO 串。"""
    return datetime(2026, 12, 1, h, m, tzinfo=UTC).isoformat()


async def test_world_wires_clock_and_ports() -> None:
    """世界的时钟就是调度器的时钟；端口表里有存储。"""
    w = make_world()
    assert w.clock is w.scheduler.clock
    assert w.ports


async def test_fake_agenda_commands_conflicts_and_undo() -> None:
    """create_event 的结果带冲突；命令交回撤回句柄；表单齐全；list_matters 能列出新事项。"""
    w = make_world()
    register_agenda_commands(w)
    first = await w.bus.dispatch(A, "agenda.create_event",
                                 {"title": "甲", "start": at(10), "end": at(11)})
    assert first.ok
    assert first.undo is not None
    assert first.data["conflicts"] == []
    second = await w.bus.dispatch(A, "agenda.create_event",
                                  {"title": "乙", "start": at(10, 30), "end": at(11, 30)})
    assert [c["kind"] for c in second.data["conflicts"]] == ["overlap"]
    matter = await w.bus.dispatch(A, "agenda.create_matter", {"title": "预算"})
    listed = await w.bus.query(A, "agenda.list_matters", {})
    assert listed == {"items": [{"id": matter.data["id"], "title": "预算", "status": "open"}]}
    undone = await w.ports[UndoRegistry].undo(A, second.undo.undo_id)  # type: ignore[attr-defined,union-attr]
    assert undone.ok
    names = {f.command for f in w.bus.forms("zh")}
    assert {"agenda.create_todo", "agenda.record_commitment", "agenda.set_reminder"} <= names


def test_model_reply_shape() -> None:
    """model_reply 造出约定形状的 tool_calls。"""
    r = model_reply(tool_call("a", x="中"), tool_call("b"), text="好")
    assert r.text == "好"
    assert [c["call_id"] for c in r.tool_calls] == ["c0", "c1"]
    assert json.loads(r.tool_calls[0]["arguments"]) == {"x": "中"}
