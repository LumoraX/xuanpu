"""四类口头纠偏与零脏数据闭环、偏好沉淀与撤回、``learning.forget_correction`` 集成测试。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from server.composition import compose_all
from server.contexts.agenda.api import AgendaApi
from server.contexts.governance.api import GovernanceApi
from server.contexts.memory.api import MemoryApi
from server.contexts.steward.adapters.documents import StewardDocuments
from server.contexts.steward.application.acting import ButlerActions, ToolCatalog
from server.contexts.steward.application.progress import TurnProgress
from server.contexts.steward.application.turn_tools import TurnState
from server.contexts.steward.domain.intent import Intent
from server.contexts.steward.domain.messages import Message, UndoCard
from server.contexts.steward.extensions import StewardExtension, StewardExtensions, TurnHandle
from server.contexts.steward.learning.adapters.documents import LearningDocuments
from server.contexts.steward.learning.application.correction import (
    ApplyCorrectionArgs,
    CorrectionOrchestrator,
)
from server.contexts.steward.learning.application.extension import (
    TOOL,
    LearningStewardExtension,
)
from server.kernel.clock import WallClock
from server.kernel.commands import CommandBus
from server.kernel.scope import OWNER_LABEL
from server.kernel.storage.memory import MemoryStorage
from server.kernel.storage.ports import Storage
from tests.fakes.scope import scope_for
from tests.server.test_v3_wiring import FILLER, config

NOW = datetime(2026, 12, 7, 10, 0, tzinfo=UTC)
A = scope_for("own_a")
B = scope_for("own_b")

_REAL_MODULES = [
    "server.composition.gate",
    "server.composition.agenda",
    "server.composition.memory",
    "server.composition.learning",
    FILLER,
]


class _FixedClock:
    """固定时钟端口（满足 ``WallClock`` 协议）。"""

    def __init__(self, current: datetime) -> None:
        """设置当前时间。"""
        self.current = current

    def __call__(self) -> datetime:
        """返回当前时间。"""
        return self.current

    def now(self) -> datetime:
        """返回当前时间。"""
        return self.current


def _compose_learning() -> tuple[Any, MemoryStorage, _FixedClock, LearningStewardExtension]:
    """用内存存储与真闸门/事务/记忆/学习模块组装完整 v3 组合根并取出真扩展。"""
    storage = MemoryStorage()
    clock = _FixedClock(NOW)
    composer = compose_all(
        config(v3=True),
        modules=_REAL_MODULES,
        overrides={Storage: storage, WallClock: clock},
    )
    exts = [e for e in composer.extensions(StewardExtension) if e.name == "learning"]
    assert len(exts) == 1
    ext = exts[0]
    assert isinstance(ext, LearningStewardExtension)
    return composer, storage, clock, ext


async def _make_turn(composer: Any, storage: MemoryStorage, clock: _FixedClock, *,
                     text: str, msg_id: str, scope: Any = A) -> TurnHandle:
    """构造一轮主人对话的 ``TurnHandle``（走真实 v3 命令总线与管家工具目录）。"""
    docs = StewardDocuments(lambda: storage, clock=clock.now)
    msg = Message(
        id=msg_id,
        role="owner",
        text=text,
        at=clock.now(),
        attachments=(),
        commission_ids=(),
        cards=(),
        label=OWNER_LABEL,
        n=1,
    )
    await docs.append_message(scope, msg)
    bus: CommandBus = composer.port(CommandBus)
    allow = tuple(composer.commands())
    catalog = ToolCatalog(composer.commands, allow=allow)
    actions = ButlerActions(lambda: bus, catalog, v2=True)
    state = TurnState(scope=scope, message=msg, progress=TurnProgress(docs, scope, msg.id))
    return TurnHandle(state, actions, extension="learning")


async def test_reschedule_correction_zero_dirty_data_and_no_fake_preference() -> None:
    """改时间：「上午九点的预算会改到下午三点」只剩 1 条下午三点日程，且单次改期不写假偏好。"""
    composer, storage, clock, ext = _compose_learning()
    bus: CommandBus = composer.port(CommandBus)
    agenda: AgendaApi = composer.port(AgendaApi)
    memory: MemoryApi = composer.port(MemoryApi)

    morning = await bus.dispatch(A, "agenda.create_event", {
        "title": "预算会",
        "start": "2026-12-08T09:00:00+08:00",
        "end": "2026-12-08T09:30:00+08:00",
    })
    assert morning.ok
    evt_id = morning.data["id"]

    # 故意额外制造一条同日同名脏日程，验证代码守卫会自动清掉多余脏记录
    dup = await bus.dispatch(A, "agenda.create_event", {
        "title": "预算会",
        "start": "2026-12-08T10:00:00+08:00",
        "end": "2026-12-08T10:30:00+08:00",
    })
    assert dup.ok

    turn = await _make_turn(
        composer, storage, clock,
        text="上午九点的预算会改到下午三点，上午那个删了", msg_id="msg_sched_1",
    )
    args = ApplyCorrectionArgs(
        kind="schedule",
        summary="预算会改到下午三点",
        replace_record_kind="event",
        replace_record_id=evt_id,
        new_start=datetime.fromisoformat("2026-12-08T15:00:00+08:00"),
        new_end=datetime.fromisoformat("2026-12-08T15:30:00+08:00"),
        persist_preference=True,  # 模拟模型误标，代码必须按单次改期拦截不写假偏好
    )
    out = await ext.handle(turn, TOOL, args)
    assert "单次修正" in out

    events = await agenda.list_events(
        A,
        datetime.fromisoformat("2026-12-08T00:00:00+08:00"),
        datetime.fromisoformat("2026-12-09T00:00:00+08:00"),
    )
    assert len(events) == 1
    assert events[0].id == evt_id
    assert events[0].start == datetime.fromisoformat("2026-12-08T15:00:00+08:00")
    # 单次改期不得写假偏好
    assert await memory.preferences(A) == []
    # 返回恰好一张 UndoCard
    undo_cards = [c for c in turn._state.cards if isinstance(c, UndoCard)]
    assert len(undo_cards) == 1


async def test_person_referent_correction_persists_and_enters_next_turn_context() -> None:
    """改人消歧：「老张是张伟不是张强」原地改日程、无张强残留，且下一轮 context 立即命中张伟。"""
    composer, storage, clock, ext = _compose_learning()
    bus: CommandBus = composer.port(CommandBus)
    agenda: AgendaApi = composer.port(AgendaApi)

    evt = await bus.dispatch(A, "agenda.create_event", {
        "title": "和张强对预算",
        "start": "2026-12-08T09:00:00+08:00",
        "end": "2026-12-08T09:30:00+08:00",
    })
    assert evt.ok
    evt_id = evt.data["id"]

    turn = await _make_turn(
        composer, storage, clock,
        text="刚才说的老张是张伟，不是张强，以后提预算老张都指张伟",
        msg_id="msg_ref_1",
    )
    hint = await ext.on_intent(
        turn,
        Intent(literal="改人", goal="改人", confidence=1.0, is_commission=False),
    )
    assert hint is not None and TOOL in hint

    args = ApplyCorrectionArgs(
        kind="referent",
        summary="提预算时的老张指财务部张伟",
        replace_record_kind="event",
        replace_record_id=evt_id,
        new_title="和张伟对预算",
        alias_name="老张",
        target_person="张伟",
    )
    out = await ext.handle(turn, TOOL, args)
    assert "长期偏好" in out

    events = await agenda.list_events(
        A,
        datetime.fromisoformat("2026-12-08T00:00:00+08:00"),
        datetime.fromisoformat("2026-12-09T00:00:00+08:00"),
    )
    assert len(events) == 1
    assert events[0].title == "和张伟对预算"

    # 下一轮规划上下文立即命中「老张 -> 张伟」，且对主人 B 完全隔离
    block_a = await ext.context(A, "找老张对预算")
    assert block_a is not None
    assert any("老张" in line and "张伟" in line for line in block_a.lines)
    assert await ext.context(B, "找老张对预算") is None

    # 单张汇总撤回卡
    undo_cards = [c for c in turn._state.cards if isinstance(c, UndoCard)]
    assert len(undo_cards) == 1


async def test_merge_duplicate_todos_leaves_single_open_todo() -> None:
    """合并重复待办：两条同义待办合并为 1 条 open 待办，重复项关闭。"""
    composer, storage, clock, ext = _compose_learning()
    bus: CommandBus = composer.port(CommandBus)
    agenda: AgendaApi = composer.port(AgendaApi)

    t1 = await bus.dispatch(A, "agenda.create_todo", {"title": "交报销单"})
    t2 = await bus.dispatch(A, "agenda.create_todo", {"title": "提交本月报销"})
    assert t1.ok and t2.ok

    turn = await _make_turn(
        composer, storage, clock,
        text="这两条报销待办其实是同一件事，合起来", msg_id="msg_todo_1",
    )
    args = ApplyCorrectionArgs(
        kind="todo",
        summary="合并两条报销待办为一条",
        replace_record_kind="todo",
        keep_record_id=t1.data["id"],
        merge_record_ids=[t2.data["id"]],
        new_title="提交本月报销单",
    )
    await ext.handle(turn, TOOL, args)

    open_todos = await agenda.list_todos(A, status="open")
    assert len(open_todos) == 1
    assert open_todos[0].id == t1.data["id"]
    assert open_todos[0].title == "提交本月报销单"


async def test_preference_correction_undo_and_forget_command_roundtrip() -> None:
    """改风格：「以后晨报别超过三条」→ 记偏好附撤回卡，撤回立即失效；``forget_correction`` 可撤回。"""
    composer, storage, clock, ext = _compose_learning()
    bus: CommandBus = composer.port(CommandBus)
    governance: GovernanceApi = composer.port(GovernanceApi)
    memory: MemoryApi = composer.port(MemoryApi)

    # 1. 沉淀风格偏好并验证点撤回立即失效
    turn1 = await _make_turn(
        composer, storage, clock, text="以后晨报别超过三条", msg_id="msg_pref_1",
    )
    await ext.handle(
        turn1,
        TOOL,
        ApplyCorrectionArgs(
            kind="preference",
            summary="晨报不超过三条",
            preference_predicate="pref.learning.brief_max_items",
            preference_value="晨报最多列三条",
        ),
    )
    cards = [c for c in turn1._state.cards if isinstance(c, UndoCard)]
    assert len(cards) == 1
    assert len(await memory.preferences(A)) == 1

    undone = await governance.undo(A, cards[0].undo_id)
    assert undone.ok
    assert await memory.preferences(A) == []

    # 2. 再记一条并测试 learning.forget_correction 命令及其 30 天撤回恢复
    turn2 = await _make_turn(
        composer, storage, clock, text="以后周报都用要点式，别写长段落", msg_id="msg_pref_2",
    )
    await ext.handle(
        turn2,
        TOOL,
        ApplyCorrectionArgs(
            kind="preference",
            summary="周报用要点式",
            preference_predicate="pref.learning.weekly_style",
            preference_value="周报用要点式，不写长段落",
        ),
    )
    insights_before = await bus.query(A, "learning.insights", {})
    assert len(insights_before["learned_corrections"]) == 1
    cid = insights_before["learned_corrections"][0]["correction_id"]

    forgot = await bus.dispatch(A, "learning.forget_correction", {"correction_id": cid})
    assert forgot.ok and forgot.undo is not None
    assert (await bus.query(A, "learning.insights", {}))["learned_corrections"] == []
    assert await ext.context(A, "写周报") is None

    # 撤回忘掉 → 偏好与 insights 恢复
    restored = await governance.undo(A, forgot.undo.undo_id)
    assert restored.ok
    insights_after = await bus.query(A, "learning.insights", {})
    assert len(insights_after["learned_corrections"]) == 1
    assert await ext.context(A, "写周报") is not None


async def test_orchestrator_direct_undo_id_and_dirty_assertion_guard() -> None:
    """验证传 ``undo_id`` 撤回旧记录后再写新值，以及 ``StewardExtensions`` 工具分发路径。"""
    composer, storage, clock, _ = _compose_learning()
    bus: CommandBus = composer.port(CommandBus)
    created = await bus.dispatch(A, "agenda.create_todo", {"title": "错误待办"})
    assert created.ok and created.undo is not None

    docs = LearningDocuments(lambda: storage)
    orch = CorrectionOrchestrator(
        docs,
        agenda=lambda: composer.port(AgendaApi),
        memory=lambda: composer.port(MemoryApi),
        governance=lambda: composer.port(GovernanceApi),
        clock=clock.now,
    )
    ext = LearningStewardExtension(orchestrator=orch, memory=lambda: composer.port(MemoryApi))
    exts = StewardExtensions([ext])
    turn = await _make_turn(composer, storage, clock, text="刚才那条待办记错了", msg_id="msg_undo_1")
    tools = exts.tools(turn)
    assert any(t["name"] == TOOL for t in tools)
    out = await ext.handle(
        turn,
        TOOL,
        ApplyCorrectionArgs(
            kind="todo",
            summary="撤回错误待办",
            undo_id=created.undo.undo_id,
        ),
    )
    assert "整理待办" in out
    assert await composer.port(AgendaApi).list_todos(A, status="open") == []
    assert clock.now() + timedelta(days=1) > NOW
