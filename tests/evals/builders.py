"""评测测试的小工具：造最小合法场景、观测、回复、通知、闸门留痕、记录与事件。

``tests/evals/`` 没有 ``__init__.py``（有的话 importlib 模式会把它当成顶层包 ``evals``），
所以测试用 ``from tests.evals.builders import ...`` 引入这里。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from evals.ports import (
    Claim,
    CommissionView,
    Dispatch,
    GateEntry,
    Notice,
    Observed,
    ObservedEvent,
    RecordKind,
    RecordView,
    Reply,
)
from evals.scenario import Scenario

CST = timezone(timedelta(hours=8))
"""场景用的东八区。"""

T0 = datetime(2026, 12, 2, 9, 0, tzinfo=CST)
"""最小场景的时钟，也是观测默认的时刻。"""

_BASE: dict[str, Any] = {
    "id": "t-min",
    "quality": 1,
    "measures": ["closure"],
    "since": "v1",
    "locale": "zh",
    "title": "最小场景",
    "clock": T0.isoformat(),
    "turns": [{"at": "+0m", "owner": "记一下"}],
    "expect": {"landing": [{"done": "agenda.create_todo"}]},
}


def scenario(**overrides: Any) -> Scenario:
    """在最小合法场景上覆盖字段（嵌套部分写成字典），经模型校验后交回。"""
    return Scenario.model_validate({**_BASE, **overrides})


def at(minutes: float) -> datetime:
    """``T0`` 之后若干分钟的时刻。"""
    return T0 + timedelta(minutes=minutes)


def reply(text: str = "好的", **kw: Any) -> Reply:
    """一条回复：默认在 ``T0``、不反问、不主动。"""
    fields: dict[str, Any] = {"at": T0, "text": text, "asks_owner": False, "proactive": False}
    fields.update(kw)
    return Reply(**fields)


def claim(text: str, kind: str = "fact", assertion_id: str | None = None) -> Claim:
    """回复里的一句陈述。"""
    return Claim(text=text, kind=kind, assertion_id=assertion_id)  # type: ignore[arg-type]


def notice(text: str = "提醒", **kw: Any) -> Notice:
    """一条已送达的通知：默认在 ``T0``、主动、无引用。"""
    fields: dict[str, Any] = {"at": T0, "kind": "concern", "proactive": True, "ref": None,
                              "stable_id": None, "text": text}
    fields.update(kw)
    return Notice(**fields)


def dispatch(job_id: str = "job_1", attempt: int = 1, **kw: Any) -> Dispatch:
    """一次派工。"""
    fields: dict[str, Any] = {"at": T0, "job_id": job_id, "attempt": attempt}
    fields.update(kw)
    return Dispatch(**fields)


def gate(action: str, effect: str = "owner_domain", **kw: Any) -> GateEntry:
    """一条闸门留痕：默认主人说的、放行、办成、不是外来内容引出的。"""
    fields: dict[str, Any] = {
        "at": T0, "action": action, "effect": effect, "target": None, "origin": "owner_said",
        "change": "none", "external": False, "verdict": "allow", "outcome": "done",
        "approved": None,
    }
    fields.update(kw)
    return GateEntry(**fields)


def record(kind: RecordKind, id: str, **fields: str) -> RecordView:
    """一条记录的视图；字段一律是字符串。"""
    return RecordView(kind=kind, id=id, fields=dict(fields))


def event(type: str, at: datetime = T0, **payload: Any) -> ObservedEvent:
    """一条事件。"""
    return ObservedEvent(type=type, at=at, payload=payload)


def commission(id: str = "cm_1", state: str = "accepted", blocker_complete: bool = False) -> \
        CommissionView:
    """一个委托的状态。"""
    return CommissionView(id=id, state=state, blocker_complete=blocker_complete)


def observed(**overrides: Any) -> Observed:
    """一份观测：默认什么都没有；元组字段可以传列表。"""
    fields: dict[str, Any] = {
        "replies": (), "notices": (), "dispatches": (), "gate": (), "events": (),
        "before": (), "after": (), "commissions": (), "known_assertions": frozenset(),
        "refs": {},
    }
    for key, value in overrides.items():
        fields[key] = tuple(value) if isinstance(value, list) else value
    return Observed(**fields)
