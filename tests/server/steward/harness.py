"""管家线的测试世界：一整套互相接好的假实现，加上假的 agenda 命令与脚本模型的造句工具。

``make_world()`` 以 ``tests.fakes.composition.fake_ports()`` 为底，把常用的假实现挂成具名字段，
共用一个内存存储与一只假时钟（``world.clock``，即 ``scheduler.clock``）。

``register_agenda_commands(world)`` 在命令总线上登记假的 agenda 命令（L4 的真实现到位前
管家线的测试靠它）：入参与 ``AgendaApi`` 同名同参，只有两处为了表单而变形（表单没有「字符串列表」
控件）：``attendees`` 是逗号分隔的字符串。处理函数调 ``FakeAgenda``，并经 ``FakeUndo`` 交回
撤回句柄（反向命令是登记在本文件里的 ``agenda.undo_fake``，只回报成功，不真的还原——
这里测的是管家怎么用命令，不是 agenda 的撤回）。

``tool_call(name, **args)`` 返回 ``{"name", "arguments"}`` 字典；``model_reply(*calls, text="")`` 把它们
造成 ``ModelResponse``，``tool_calls`` 的形状是 ``{"call_id", "name", "arguments": JSON 串}``。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime  # noqa: TC003 —— pydantic 模型字段要运行时解析
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, Field

from server.contexts.agenda.api import UNSET, AgendaApi, CommitmentDue
from server.contexts.governance.api import GovernanceApi
from server.contexts.memory.api import MemoryApi
from server.contexts.steward.commission.api import CommissionApi
from server.contexts.vault.api import VaultApi
from server.contexts.workshop.api import WorkshopApi
from server.kernel.commands import CommandBus, CommandResult, CommandSpec, QuerySpec
from server.kernel.connectors.sources import SourceDirectory
from server.kernel.events.ports import EventSubscriber
from server.kernel.forms import form_from_model
from server.kernel.gate.ports import EffectClass, UndoRegistry
from server.kernel.models.ports import ModelGateway, ModelResponse, Usage, UsageBudget
from server.kernel.notify.ports import Notifier
from server.kernel.owner.ports import OwnerProfiles
from server.kernel.scope import OWNER_LABEL
from server.kernel.storage.ports import Storage
from server.kernel.workflow.ports import Scheduler
from tests.fakes.composition import fake_ports

if TYPE_CHECKING:
    from server.kernel.commands import CommandContext, InMemoryCommandBus
    from server.kernel.events.memory import InMemoryEventBus
    from server.kernel.scope import Label, Scope
    from tests.fakes.agenda import FakeAgenda
    from tests.fakes.commission import FakeCommission
    from tests.fakes.governance import FakeGovernance
    from tests.fakes.memory import FakeMemory
    from tests.fakes.models import FakeBudget, ScriptedModel
    from tests.fakes.notify import RecordingNotifier
    from tests.fakes.owner import FakeOwnerProfiles
    from tests.fakes.scheduler import FakeClock, FakeScheduler
    from tests.fakes.sources import FakeSourceDirectory
    from tests.fakes.vault import FakeVault
    from tests.fakes.workshop import FakeWorkshop

MATTERS = "agenda.matter"
"""假 agenda 存事项的集合（只在测试里有）。"""
SECTION = "matters"


@dataclass
class World:
    """一套互相接好的假实现；``ports`` 以端口类型为键，其余是同一批对象的具名引用。"""

    ports: dict[type[Any], object]
    storage: Storage
    clock: FakeClock
    bus: InMemoryCommandBus
    model: ScriptedModel
    agenda: FakeAgenda
    memory: FakeMemory
    vault: FakeVault
    workshop: FakeWorkshop
    commission: FakeCommission
    governance: FakeGovernance
    notifier: RecordingNotifier
    budget: FakeBudget
    scheduler: FakeScheduler
    events: InMemoryEventBus
    directory: FakeSourceDirectory
    profiles: FakeOwnerProfiles


def make_world() -> World:
    """造一个新世界；每个测试各用各的。"""
    ports = fake_ports()
    scheduler: FakeScheduler = ports[Scheduler]  # type: ignore[assignment]
    return World(
        ports=ports,
        storage=ports[Storage],  # type: ignore[arg-type]
        clock=scheduler.clock,
        bus=ports[CommandBus],  # type: ignore[arg-type]
        model=ports[ModelGateway],  # type: ignore[arg-type]
        agenda=ports[AgendaApi],  # type: ignore[arg-type]
        memory=ports[MemoryApi],  # type: ignore[arg-type]
        vault=ports[VaultApi],  # type: ignore[arg-type]
        workshop=ports[WorkshopApi],  # type: ignore[arg-type]
        commission=ports[CommissionApi],  # type: ignore[arg-type]
        governance=ports[GovernanceApi],  # type: ignore[arg-type]
        notifier=ports[Notifier],  # type: ignore[arg-type]
        budget=ports[UsageBudget],  # type: ignore[arg-type]
        scheduler=scheduler,
        events=ports[EventSubscriber],  # type: ignore[arg-type]
        directory=ports[SourceDirectory],  # type: ignore[arg-type]
        profiles=ports[OwnerProfiles],  # type: ignore[arg-type]
    )


def _label(zh: str, en: str) -> dict[str, Any]:
    """表单字段的中英文案。"""
    return {"label": {"zh": zh, "en": en}}


class CreateTodo(BaseModel):
    """新建待办。"""

    title: str = Field(json_schema_extra=_label("标题", "Title"))
    due: datetime | None = Field(None, json_schema_extra=_label("截止", "Due"))
    matter_id: str | None = Field(None, json_schema_extra=_label("所属事项", "Matter"))


class UpdateTodo(BaseModel):
    """改待办；没给的字段不动。"""

    todo_id: str = Field(json_schema_extra=_label("待办", "Todo"))
    title: str | None = Field(None, json_schema_extra=_label("标题", "Title"))
    due: datetime | None = Field(None, json_schema_extra=_label("截止", "Due"))
    matter_id: str | None = Field(None, json_schema_extra=_label("所属事项", "Matter"))


class CompleteTodo(BaseModel):
    """完成待办。"""

    todo_id: str = Field(json_schema_extra=_label("待办", "Todo"))


class CreateEvent(BaseModel):
    """新建日程。"""

    title: str = Field(json_schema_extra=_label("标题", "Title"))
    start: datetime = Field(json_schema_extra=_label("开始", "Start"))
    end: datetime = Field(json_schema_extra=_label("结束", "End"))
    attendees: str | None = Field(None, json_schema_extra=_label("参加的人（逗号分隔）",
                                                                "Attendees (comma separated)"))


class UpdateEvent(BaseModel):
    """改日程；没给的字段不动。"""

    event_id: str = Field(json_schema_extra=_label("日程", "Event"))
    title: str | None = Field(None, json_schema_extra=_label("标题", "Title"))
    start: datetime | None = Field(None, json_schema_extra=_label("开始", "Start"))
    end: datetime | None = Field(None, json_schema_extra=_label("结束", "End"))
    attendees: str | None = Field(None, json_schema_extra=_label("参加的人（逗号分隔）",
                                                                "Attendees (comma separated)"))


class SetReminder(BaseModel):
    """设提醒。"""

    at: datetime = Field(json_schema_extra=_label("时间", "At"))
    text: str = Field(json_schema_extra=_label("内容", "Text"))
    matter_id: str | None = Field(None, json_schema_extra=_label("所属事项", "Matter"))


class CreateMatter(BaseModel):
    """新建事项。"""

    title: str = Field(json_schema_extra=_label("标题", "Title"))
    description: str | None = Field(None, json_schema_extra=_label("说明", "Description"))


class RecordCommitment(BaseModel):
    """记一件承诺。"""

    title: str = Field(json_schema_extra=_label("标题", "Title"))
    due_at: datetime = Field(json_schema_extra=_label("到期", "Due"))
    counterparty: str | None = Field(None, json_schema_extra=_label("对方", "Counterparty"))
    direction: Literal["owner_promised", "promised_to_owner"] = Field(
        "owner_promised", json_schema_extra=_label("方向", "Direction"))
    matter_id: str | None = Field(None, json_schema_extra=_label("所属事项", "Matter"))
    source_message_id: str | None = Field(None, json_schema_extra=_label("出自哪条话",
                                                                        "Source message"))


class UndoFake(BaseModel):
    """假的反向命令：只回报成功。"""

    ref: str = Field(json_schema_extra=_label("对象", "Ref"))


class NoParams(BaseModel):
    """不带参数的查询。"""


def _split(attendees: str | None) -> tuple[str, ...]:
    """逗号分隔的参加者变成元组。"""
    return tuple(a.strip() for a in (attendees or "").split(",") if a.strip())


def _label_of(ctx: CommandContext) -> Label:
    """R3：用到外部内容的新建标 ``trust="external"``，否则是主人标签（契约第 6 节）。"""
    for label in ctx.labels:
        if label.trust == "external":
            return label
    return OWNER_LABEL


def _changes(model: BaseModel, *names: str) -> dict[str, Any]:
    """入参里调用方显式给了的字段（没给的用 ``UNSET``）。"""
    given = model.model_fields_set
    return {n: getattr(model, n) if n in given else UNSET for n in names}


def register_agenda_commands(world: World) -> None:
    """在世界的命令总线上登记假的 agenda 命令与 ``agenda.list_matters`` 查询。"""
    agenda, bus = world.agenda, world.bus
    undo: UndoRegistry = world.ports[UndoRegistry]  # type: ignore[assignment]

    async def done(scope: Scope, command: str, ref: str, summary: str,
                   data: dict[str, Any] | None = None) -> CommandResult:
        """办成之后登记撤回句柄，交回 ``data={"id": ref, ...}``。"""
        handle = await undo.register(scope, command="agenda.undo_fake",
                                     inverse={"ref": ref}, summary=summary)
        return CommandResult(ok=True, data={"id": ref, **(data or {})}, undo=handle)

    async def create_todo(scope: Scope, m: BaseModel, ctx: CommandContext) -> CommandResult:
        """新建待办。"""
        assert isinstance(m, CreateTodo)
        todo = await agenda.create_todo(scope, m.title, due=m.due, matter_id=m.matter_id,
                                        source="butler", label=_label_of(ctx))
        return await done(scope, "agenda.create_todo", todo.id, f"新建待办：{m.title}")

    async def update_todo(scope: Scope, m: BaseModel, ctx: CommandContext) -> CommandResult:
        """改待办。"""
        assert isinstance(m, UpdateTodo)
        todo = await agenda.update_todo(scope, m.todo_id,
                                        **_changes(m, "title", "due", "matter_id"))
        return await done(scope, "agenda.update_todo", todo.id, f"改了待办：{todo.title}")

    async def complete_todo(scope: Scope, m: BaseModel, ctx: CommandContext) -> CommandResult:
        """完成待办。"""
        assert isinstance(m, CompleteTodo)
        todo = await agenda.complete_todo(scope, m.todo_id)
        return await done(scope, "agenda.complete_todo", todo.id, f"完成待办：{todo.title}")

    async def create_event(scope: Scope, m: BaseModel, ctx: CommandContext) -> CommandResult:
        """新建日程；结果带上与新日程有关的冲突。"""
        assert isinstance(m, CreateEvent)
        event = await agenda.create_event(scope, m.title, m.start, m.end,
                                          attendees=_split(m.attendees), source="butler",
                                          label=_label_of(ctx))
        found = await agenda.conflicts(scope, m.start, m.end)
        mine = [{"kind": c.kind, "first_ref": c.first_ref, "second_ref": c.second_ref,
                 "gap_minutes": c.gap_minutes}
                for c in found if event.id in (c.first_ref, c.second_ref)]
        return await done(scope, "agenda.create_event", event.id, f"新建日程：{m.title}",
                          {"conflicts": mine})

    async def update_event(scope: Scope, m: BaseModel, ctx: CommandContext) -> CommandResult:
        """改日程。"""
        assert isinstance(m, UpdateEvent)
        changes = _changes(m, "title", "start", "end")
        if "attendees" in m.model_fields_set:
            changes["attendees"] = _split(m.attendees)
        event = await agenda.update_event(scope, m.event_id, **changes)
        return await done(scope, "agenda.update_event", event.id, f"改了日程：{event.title}")

    async def set_reminder(scope: Scope, m: BaseModel, ctx: CommandContext) -> CommandResult:
        """设提醒。"""
        assert isinstance(m, SetReminder)
        rem = await agenda.set_reminder(scope, m.at, m.text, matter_id=m.matter_id,
                                        label=_label_of(ctx))
        return await done(scope, "agenda.set_reminder", rem.id, f"设了提醒：{m.text}")

    async def create_matter(scope: Scope, m: BaseModel, ctx: CommandContext) -> CommandResult:
        """新建事项（存进假的 ``agenda.matter`` 集合）。"""
        assert isinstance(m, CreateMatter)
        async with world.storage.unit_of_work(scope) as uow:
            n = len((await world.storage.documents.query(scope, MATTERS, limit=200)).items)
            ref = f"mat_{n + 1}"
            await uow.documents.put(
                scope, MATTERS, ref,
                {"title": m.title, "description": m.description, "status": "open"},
                label=OWNER_LABEL, expected_version=None)
        return await done(scope, "agenda.create_matter", ref, f"新建事项：{m.title}")

    async def record_commitment(scope: Scope, m: BaseModel,
                                ctx: CommandContext) -> CommandResult:
        """记承诺（放进 ``FakeAgenda`` 的到期承诺）。"""
        assert isinstance(m, RecordCommitment)
        ref = f"cmt_{abs(hash((scope.owner_id, m.title, m.due_at))) % 10**8}"
        await agenda.add_commitment(scope, CommitmentDue(ref, m.title, m.due_at,
                                                         m.counterparty))
        return await done(scope, "agenda.record_commitment", ref, f"记下承诺：{m.title}",
                          {"direction": m.direction, "matter_id": m.matter_id,
                           "source_message_id": m.source_message_id})

    async def undo_fake(scope: Scope, m: BaseModel, ctx: CommandContext) -> CommandResult:
        """假的反向命令。"""
        assert isinstance(m, UndoFake)
        return CommandResult(ok=True, data={"id": m.ref})

    async def list_matters(scope: Scope, params: BaseModel) -> dict[str, Any]:
        """列事项。"""
        page = await world.storage.documents.query(scope, MATTERS, order_by="id", limit=200)
        return {"items": [{"id": d.id, "title": d.body["title"], "status": d.body["status"]}
                          for d in page.items]}

    def spec(name: str, model: type[BaseModel], handler: Any, zh: str, en: str, *,
             change: Literal["create", "modify"], undoable: bool = True) -> CommandSpec:
        """一条假命令的声明：主人自己的地盘，带表单。"""
        return CommandSpec(name=name, input_model=model, handler=handler,
                           form=form_from_model(model, section=SECTION),
                           effect=EffectClass.OWNER_DOMAIN, change=change,
                           title={"zh": zh, "en": en}, undoable=undoable)

    for s in (
        spec("agenda.create_todo", CreateTodo, create_todo, "新建待办", "Create todo",
             change="create"),
        spec("agenda.update_todo", UpdateTodo, update_todo, "改待办", "Update todo",
             change="modify"),
        spec("agenda.complete_todo", CompleteTodo, complete_todo, "完成待办", "Complete todo",
             change="modify"),
        spec("agenda.create_event", CreateEvent, create_event, "新建日程", "Create event",
             change="create"),
        spec("agenda.update_event", UpdateEvent, update_event, "改日程", "Update event",
             change="modify"),
        spec("agenda.set_reminder", SetReminder, set_reminder, "设提醒", "Set reminder",
             change="create"),
        spec("agenda.create_matter", CreateMatter, create_matter, "新建事项", "Create matter",
             change="create"),
        spec("agenda.record_commitment", RecordCommitment, record_commitment, "记承诺",
             "Record commitment", change="create"),
        spec("agenda.undo_fake", UndoFake, undo_fake, "撤回（假）", "Undo (fake)",
             change="modify", undoable=False),
    ):
        bus.register(s)
    bus.register_query(QuerySpec("agenda.list_matters", NoParams, list_matters))


def tool_call(name: str, **args: Any) -> dict[str, Any]:
    """脚本里的一次工具调用：``{"name": 工具名, "arguments": 参数}``，交给 ``model_reply``。"""
    return {"name": name, "arguments": args}


def model_reply(*calls: dict[str, Any], text: str = "") -> ModelResponse:
    """造一条脚本模型的回答：文字加上若干工具调用（``call_id`` 依次是 c0、c1……）。"""
    tool_calls = [{"call_id": f"c{i}", "name": c["name"],
                   "arguments": json.dumps(c["arguments"], ensure_ascii=False, default=str)}
                  for i, c in enumerate(calls)]
    return ModelResponse(text=text, tool_calls=tool_calls, citations=[],
                         usage=Usage(10, 5, Decimal("0.001")))
