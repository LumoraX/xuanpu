"""舞台映射与查询：不编造、等主人的标志、最近 200 条、语言、主人隔离。"""

from __future__ import annotations

import json
import logging
import random
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator, FormatChecker
from pydantic import BaseModel, ConfigDict

import server.kernel.events.registry as registry
from server.contexts.experience.stage import StageService, stage_event
from server.contexts.steward.commission import events as _commission_events  # noqa: F401
from server.kernel.scope import OWNER_LABEL, Actor
from server.kernel.storage.memory import MemoryStorage
from tests.fakes.owner import FakeOwnerProfiles
from tests.fakes.scope import scope_for

_SCHEMA = json.loads(Path("spec/experience/v1/stage-event.schema.json").read_text("utf-8"))
_VALIDATOR = Draft202012Validator(_SCHEMA, format_checker=FormatChecker())
T0 = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)
A = scope_for("own_a")
BUTLER = A.as_actor(Actor("butler", "butler"))
ARTISAN = A.as_actor(Actor("artisan", "a1"))


class _Loose(BaseModel):
    """替身 payload 模型。"""

    model_config = ConfigDict(extra="forbid")
    job_id: str = "j1"
    artisan_id: str = "a"
    relay_from: list[str] = []
    attempt: int = 1
    reason_code: str = "x"
    needs: str = ""
    decision_id: str = "d1"
    kind: str = "k"
    summary: str = "s"


@pytest.fixture(autouse=True)
def _stand_ins(monkeypatch: pytest.MonkeyPatch) -> None:
    """尚未登记的 workshop / governance 事件用替身登记。"""
    for name in ("workshop.JobStarted", "workshop.JobBlocked", "governance.DecisionRequested"):
        try:
            registry.registered(name)
        except registry.UnknownEventType:
            monkeypatch.setitem(registry._REGISTRY, name, _Loose)


def _service(storage: MemoryStorage, locale: str = "zh-CN") -> StageService:
    """造舞台服务。"""
    profiles = FakeOwnerProfiles(locale=locale)
    return StageService(lambda: storage, lambda: profiles)


async def _append(storage: MemoryStorage, scope: Any, type: str, payload: dict[str, Any],
                  commission_id: str | None = "c-1") -> None:
    """用 scope 写一条事件。"""
    async with storage.unit_of_work(scope) as uow:
        uow.events.append(type, payload, label=OWNER_LABEL, commission_id=commission_id)


def _opened(i: int = 1) -> dict[str, Any]:
    """CommissionOpened 的 payload。"""
    return {"commission_id": f"c-{i}", "brief": "b", "source_message_id": "m", "at": T0}


def _blocked(needs_owner: bool) -> dict[str, Any]:
    """CommissionBlocked 的 payload。"""
    return {"commission_id": "c-1", "reason": "r", "alternatives": [],
            "needs_from_owner": "x", "needs_owner": needs_owner, "at": T0}


def _started() -> dict[str, Any]:
    """JobStarted 的 payload（字段与工坊的真模型一致，真模型先登记时也能过校验）。"""
    return {"job_id": "j", "artisan_id": "document", "relay_from": [], "attempt": 1}


def _job_blocked(needs: str) -> dict[str, Any]:
    """JobBlocked 的 payload（字段与工坊的真模型一致）。"""
    return {"job_id": "j", "reason_code": "needs_input", "needs": needs}


async def test_stage_never_fabricates(monkeypatch: pytest.MonkeyPatch) -> None:
    """随机混合事件：映射出的都是真实事件、表内类型、管家或匠人，且过 schema。"""
    rng = random.Random(3)
    storage = MemoryStorage(clock=lambda: T0)
    scopes = [A, BUTLER, ARTISAN, scope_for("own_a", Actor("system", "sched"))]
    kinds = ["steward.CommissionOpened", "test.Other", "workshop.JobStarted",
             "steward.CommissionBlocked", "test.Noise"]
    for _ in range(300):
        type = rng.choice(kinds)
        payload: dict[str, Any] = (
            _opened() if type == "steward.CommissionOpened"
            else _blocked(rng.random() < 0.5) if type == "steward.CommissionBlocked"
            else _started() if type == "workshop.JobStarted" else {})
        if type.startswith("test."):
            monkeypatch.setitem(registry._REGISTRY, type, _Loose)  # 用例结束自动撤掉
        await _append(storage, rng.choice(scopes), type, payload)
    log = {e.event_id: e for e in await storage.read(A, limit=1000)}
    result = await _service(storage).stage(A, after_seq=0)
    assert result["events"]
    for item in result["events"]:
        assert not list(_VALIDATOR.iter_errors(item))
        env = log[item["event_ref"]]
        assert env.type in {"steward.CommissionOpened", "workshop.JobStarted",
                            "steward.CommissionBlocked"}
        assert env.actor.kind in {"butler", "artisan"}
    expected = sum(1 for e in log.values() if e.actor.kind in {"butler", "artisan"}
                   and not e.type.startswith("test."))
    assert len(result["events"]) == expected


async def test_waiting_for_owner_flags() -> None:
    """需要主人的卡住与决策请求为真，其余为假。"""
    storage = MemoryStorage(clock=lambda: T0)
    await _append(storage, BUTLER, "steward.CommissionBlocked", _blocked(True))
    await _append(storage, BUTLER, "steward.CommissionBlocked", _blocked(False))
    await _append(
        storage, BUTLER, "governance.DecisionRequested",
        {"decision_id": "d1", "kind": "confirm", "summary": "s"},
    )
    await _append(storage, ARTISAN, "workshop.JobBlocked", _job_blocked("n"))
    await _append(storage, ARTISAN, "workshop.JobBlocked", _job_blocked(""))
    events = (await _service(storage).stage(A, after_seq=None))["events"]
    assert [e["waiting_for_owner"] for e in events] == [True, False, True, True, False]


async def test_recent_200_without_after_seq() -> None:
    """不带游标只给最后 200 条；带游标给其后的。"""
    storage = MemoryStorage(clock=lambda: T0)
    for i in range(600):
        await _append(storage, BUTLER, "steward.CommissionOpened", _opened(i))
    service = _service(storage)
    result = await service.stage(A, after_seq=None)
    refs = [e["event_ref"] for e in result["events"]]
    log = await storage.read(A, limit=1000)
    assert refs == [e.event_id for e in log[-200:]]
    assert result["last_seq"] == 600
    tail = await service.stage(A, after_seq=590)
    assert len(tail["events"]) == 10 and tail["last_seq"] == 600


async def test_last_seq_advances_past_unmapped() -> None:
    """后面全是表外事件时，last_seq 仍推到日志头。"""
    storage = MemoryStorage(clock=lambda: T0)
    await _append(storage, BUTLER, "steward.CommissionOpened", _opened())
    for _ in range(3):
        await _append(storage, A, "steward.CommissionOpened", _opened())  # 主人写的，不上舞台
    result = await _service(storage).stage(A, after_seq=1)
    assert result == {"events": [], "last_seq": 4}
    assert await _service(storage).stage(scope_for("own_zz"), after_seq=None) == {
        "events": [], "last_seq": 0}


async def test_locale_from_profile() -> None:
    """语言取自主人资料。"""
    storage = MemoryStorage(clock=lambda: T0)
    await _append(storage, BUTLER, "steward.CommissionOpened", _opened())
    en = await _service(storage, "en").stage(A, after_seq=None)
    zh = await _service(storage, "zh-CN").stage(A, after_seq=None)
    assert en["events"][0]["action"] == "Took on a commission"
    assert zh["events"][0]["action"] == "接下了一件委托"


async def test_stage_is_owner_scoped() -> None:
    """别的主人的事件看不到。"""
    storage = MemoryStorage(clock=lambda: T0)
    other = scope_for("own_b").as_actor(Actor("butler", "butler"))
    await _append(storage, other, "steward.CommissionOpened", _opened())
    assert (await _service(storage).stage(A, after_seq=None))["events"] == []
    assert len((await _service(storage).stage(scope_for("own_b"), after_seq=None))["events"]) == 1


async def test_stage_event_none_for_unmapped() -> None:
    """表外类型与非管家执行者映射为 None。"""
    storage = MemoryStorage(clock=lambda: T0)
    await _append(storage, A, "steward.CommissionOpened", _opened())
    env = (await storage.read(A))[0]
    assert stage_event(env, locale="en") is None


def test_test_types_do_not_leak_into_registry() -> None:
    """上面用例临时登记的 test.* 类型不留在全局登记表里。"""
    for name in ("test.Other", "test.Noise"):
        with pytest.raises(registry.UnknownEventType):
            registry.registered(name)


class _Malformed(BaseModel):
    """坏 payload 的替身模型：步骤 kind 不在表里、卡住没有 needs_owner。"""

    model_config = ConfigDict(extra="forbid")
    kind: str = "暗号-不在表里"
    note: str = "机密-内容"


async def test_malformed_payload_maps_to_none(monkeypatch: pytest.MonkeyPatch,
                                              caplog: pytest.LogCaptureFixture) -> None:
    """映射时 payload 形状不对：这条不上舞台（None），只记事件类型与异常类名，查询照常。"""
    caplog.set_level(logging.DEBUG, logger="server.contexts.experience.stage.mapping")
    for name in ("steward.CommissionStepRecorded", "steward.CommissionBlocked"):
        monkeypatch.setitem(registry._REGISTRY, name, _Malformed)
    storage = MemoryStorage(clock=lambda: T0)
    await _append(storage, BUTLER, "steward.CommissionStepRecorded", {})
    await _append(storage, BUTLER, "steward.CommissionBlocked", {})
    await _append(storage, BUTLER, "steward.CommissionOpened", _opened())
    envs = await storage.read(A, limit=10)
    assert stage_event(envs[0], locale="zh") is None
    assert stage_event(envs[1], locale="zh") is None
    result = await _service(storage).stage(A, after_seq=0)
    assert [e["event_ref"] for e in result["events"]] == [envs[2].event_id]
    warnings = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert warnings and all("KeyError" in m for m in warnings)
    assert any("steward.CommissionStepRecorded" in m for m in warnings)
    assert "机密" not in caplog.text and "暗号" not in caplog.text


async def test_stage_world_includes_all_open_todos_including_overdue_and_future() -> None:
    """舞台世界返回全部未完成待办（含已逾期、未来与无期限，逾期排最前），为空时不带 world 键。"""
    from datetime import timedelta

    from server.contexts.experience.stage.service import load_stage_world
    from server.kernel.commands import CommandNotFound
    from tests.fakes.agenda import FakeAgenda

    class _EmptyBus:
        """未登记可选查询的假总线。"""

        async def query(self, scope: Any, name: str, params: Any) -> Any:
            """可选查询未登记时抛 CommandNotFound。"""
            raise CommandNotFound(name)

    storage = MemoryStorage(clock=lambda: T0)
    profiles = FakeOwnerProfiles(locale="zh-CN")
    agenda = FakeAgenda(clock=lambda: T0)
    bus: Any = _EmptyBus()
    svc = StageService(
        lambda: storage, lambda: profiles,
        world_loader=lambda scope: load_stage_world(
            scope, agenda=lambda: agenda, bus=lambda: bus, clock=lambda: T0))
    # 空世界时省略 world 键
    empty = await svc.stage(A, after_seq=None)
    assert empty == {"events": [], "last_seq": 0}

    # 建一条已逾期、一条未来、一条无期限、一条已完成待办
    overdue = await agenda.create_todo(A, "逾期交付", due=T0 - timedelta(days=2))
    future = await agenda.create_todo(A, "下周复盘", due=T0 + timedelta(days=5))
    nodue = await agenda.create_todo(A, "整理资料")
    done = await agenda.create_todo(A, "已做完的事", due=T0 - timedelta(days=1))
    await agenda.complete_todo(A, done.id)

    loaded = await svc.stage(A, after_seq=None)
    world = loaded["world"]
    assert [t["id"] for t in world["todos"]] == [overdue.id, future.id, nodue.id]
    assert [t["overdue"] for t in world["todos"]] == [True, False, False]
    assert all(t["done"] is False for t in world["todos"])
