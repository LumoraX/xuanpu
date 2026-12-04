"""门后执行的契约（W3-0 契约稿第 4.1–4.3、11.1 节；开工前收口 C21、C25、C34）。

``DeferredContract`` 只写不跑（类名不以 ``Test`` 开头）；运行文件继承它并实现钩子：

- ``make_bus() -> DeferredRig``：一套第二版的命令总线、闸门（第二版表；久不回规划对
  ``on_silence`` 非空的请求给 ``wait_until = T + 24 小时``）、暂存、门后执行的处理器、可拨的
  假时钟（从 ``T`` 起）与它们共用的存储；``handler_calls`` 是空列表。示例命令由套件登记。
- ``outcome(rig, decision_id)``：判定上记下的动作结果（没记为 ``None``）。
- ``events(rig, type)``：主人 A 某一类事件（缺省经存储的 ``EventReader.read`` 读）。

用例里管家拟的对外消息都停在门前（R12）；拍板、久不回结论与收回经闸门做，由它们投出的事件
原样交给处理器的两个分支（真组合里两者订阅同样的事件、各取所需）。
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, cast

import anyio
import pytest
from pydantic import BaseModel, ConfigDict, Field

from server.kernel.commands import (
    BUSY_REASON,
    CommandContext,
    CommandResult,
    CommandSpec,
    InMemoryCommandBus,
)
from server.kernel.commands_deferred import (
    COLLECTION,
    DEFERRED_SWEEP_KEY,
    DEFERRED_SWEEP_TOPIC,
    KEY_COLLECTION,
    DeferredRunner,
)
from server.kernel.events.envelope import EventEnvelope
from server.kernel.forms import form_from_model
from server.kernel.gate.ports import Counterparty, EffectClass, GateFacts, Origin
from server.kernel.gate.seal import SealKey
from server.kernel.scope import OWNER_LABEL, Actor, Compartment, OwnerId, Scope
from server.kernel.storage.ports import BlobRef, NotFound
from tests.fakes.gate import TableGate
from tests.fakes.models import FakeBudget
from tests.fakes.scope import scope_for, system_scope

if TYPE_CHECKING:
    from server.kernel.commands_deferred import DeferredCommand, DeferredState, DeferredStore
    from server.kernel.events.ports import EventReader
    from server.kernel.gate.ports import Gate, GateDecision, GateRequest
    from server.kernel.storage.ports import Storage
    from server.kernel.workflow.ports import Scheduler
    from tests.fakes.scheduler import FakeClock

__all__ = ["BUTLER", "OWNER", "SYSTEM", "T", "DeferredContract", "DeferredRig"]

T = datetime(2026, 12, 3, 9, 0, tzinfo=UTC)
"""假时钟的起点。"""

OWNER = scope_for("own_a")
BUTLER = OWNER.as_actor(Actor("butler", "butler"))
SYSTEM = system_scope("own_a", "commands.deferred")
ALL: set[DeferredState] = {"provisional", "waiting", "running", "done", "failed", "unknown",
                           "void"}
FAR = datetime(2100, 1, 1, tzinfo=UTC)
SEND = {"to": "老张", "text": "我晚十分钟到"}


@dataclass
class DeferredRig:
    """一套门后执行：总线、闸门、暂存、处理器、时钟、处理函数的调用记录、存储与定时器。"""

    bus: InMemoryCommandBus
    gate: Gate
    store: DeferredStore
    runner: DeferredRunner
    clock: FakeClock
    handler_calls: list[CommandContext]
    storage: Storage
    scheduler: Scheduler
    handler_scopes: list[Scope] = field(default_factory=list)


def _label(zh: str, en: str) -> Any:
    """表单字段的中英文案。"""
    return {"label": {"zh": zh, "en": en}}


class SendInput(BaseModel):
    """示例对外发送的入参。"""

    model_config = ConfigDict(extra="forbid")

    to: str = Field(json_schema_extra=_label("发给", "To"))
    text: str = Field(json_schema_extra=_label("内容", "Text"))


class SendInputV2(BaseModel):
    """「升级」后的入参：多了一个必填字段，旧暂存再校验过不了。"""

    model_config = ConfigDict(extra="forbid")

    to: str = Field(json_schema_extra=_label("发给", "To"))
    text: str = Field(json_schema_extra=_label("内容", "Text"))
    channel: str = Field(json_schema_extra=_label("渠道", "Channel"))


class FileSendInput(BaseModel):
    """带文件的示例对外发送。"""

    model_config = ConfigDict(extra="forbid")

    to: str = Field(json_schema_extra=_label("发给", "To"))
    file: BlobRef = Field(json_schema_extra=_label("文件", "File"))


def specs(calls: list[CommandContext], *, model: type[BaseModel] = SendInput,
          scopes: list[Scope] | None = None) -> list[CommandSpec]:
    """示例命令：``demo.send``（正文是 ``boom`` 时处理函数抛错）与带文件的 ``demo.send_file``。"""

    async def send(scope: Scope, payload: BaseModel, ctx: CommandContext) -> CommandResult:
        """记下上下文与作用域；正文是 ``boom`` 时抛错（可能已经发出去了）。"""
        calls.append(ctx)
        if scopes is not None:
            scopes.append(scope)
        if getattr(payload, "text", None) == "boom":
            raise RuntimeError("渠道断了")
        return CommandResult(ok=True, data={"sent": True}, receipt_ref="rcp_1")

    async def facts(scope: Scope, payload: BaseModel) -> GateFacts:
        """从入参算事实。"""
        to = cast("SendInput", payload).to
        return GateFacts(counterparty=(Counterparty("c:" + to, to),),
                         content=(str(getattr(payload, "text", "附件")),), channel="message")

    title = {"zh": "发消息", "en": "Send"}
    return [
        CommandSpec(name="demo.send", input_model=model, handler=send,
                    form=form_from_model(model, section="matters"),
                    effect=EffectClass.OUTWARD, title=title, change="create",
                    target_field="to", facts=facts),
        CommandSpec(name="demo.send_file", input_model=FileSendInput, handler=send,
                    form=form_from_model(FileSendInput, section="files"),
                    effect=EffectClass.OUTWARD, title=title, change="create",
                    target_field="to", facts=facts),
    ]


def register(bus: InMemoryCommandBus, calls: list[CommandContext], *,
             model: type[BaseModel] = SendInput,
             scopes: list[Scope] | None = None) -> InMemoryCommandBus:
    """把示例命令登记到总线上，交回总线。"""
    for spec in specs(calls, model=model, scopes=scopes):
        bus.register(spec)
    return bus


def timer_envelope(seq: int = 1, topic: str = DEFERRED_SWEEP_TOPIC) -> EventEnvelope:
    """一条清理定时到点的 ``workflow.TimerFired``。"""
    return EventEnvelope(
        event_id=f"evt_timer_{seq}", owner_id=OwnerId("own_a"), seq=seq,
        type="workflow.TimerFired", actor=SYSTEM.actor, label=OWNER_LABEL, at=T,
        commission_id=None, causation_id=None,
        payload={"key": DEFERRED_SWEEP_KEY, "topic": topic, "payload": {},
                 "late_by_seconds": 0.0})


class _BeforeAttach:
    """闸门替身：判完就让主人批准、把拍板事件交给处理器，之后才交回——拍板事件先于 ``attach``。"""

    def __init__(self, suite: DeferredContract, rig: DeferredRig) -> None:
        """包住真闸门。"""
        self._suite = suite
        self._rig = rig

    async def decide(self, request: GateRequest) -> GateDecision:
        """判定、批准、投递 ``DecisionMade``，再交回判定。"""
        decision = await self._rig.gate.decide(request)
        await self._rig.gate.resolve(OWNER, decision.decision_id, approved=True)
        await self._suite.deliver(self._rig, await self._suite.last(self._rig, "DecisionMade"))
        return decision

    async def record(self, scope: Scope, decision_id: str, **kw: Any) -> None:
        """转给真闸门。"""
        await self._rig.gate.record(scope, decision_id, **kw)


class _Broken:
    """闸门替身：判定时抛错（写了暂存、还没过闸）。"""

    async def decide(self, request: GateRequest) -> GateDecision:
        """一律抛错。"""
        raise RuntimeError("闸门的库连不上")


class _Yielding:
    """暂存替身：查完「同一幂等键在等的」之后让出一次，让两个并发请求都查不到对方。"""

    def __init__(self, store: DeferredStore) -> None:
        """包住真暂存。"""
        self._store = store

    def __getattr__(self, name: str) -> Any:
        """其余方法原样转给真暂存。"""
        return getattr(self._store, name)

    async def waiting_for_key(self, scope: Scope, idempotency_key: str) -> DeferredCommand | None:
        """查完让出一次。"""
        found = await self._store.waiting_for_key(scope, idempotency_key)
        await asyncio.sleep(0)
        return found


class DeferredContract:
    """门后执行的契约用例。"""

    def make_bus(self) -> DeferredRig:
        """造一套第二版的门后执行（见模块文档）。"""
        raise NotImplementedError

    async def outcome(self, rig: DeferredRig, decision_id: str) -> str | None:
        """判定上记下的动作结果。"""
        raise NotImplementedError

    async def events(self, rig: DeferredRig, type: str) -> list[EventEnvelope]:
        """主人 A 的某一类事件，按先后。"""
        reader = cast("EventReader", rig.storage)
        return await reader.read(OWNER, types={type})

    # ---- 辅助 ----

    def rig(self) -> DeferredRig:
        """造一套并登记示例命令。"""
        rig = self.make_bus()
        register(rig.bus, rig.handler_calls, scopes=rig.handler_scopes)
        return rig

    async def last(self, rig: DeferredRig, name: str) -> EventEnvelope:
        """最近一条 ``governance.<name>``。"""
        found = await self.events(rig, f"governance.{name}")
        assert found, f"没有 governance.{name} 事件"
        return found[-1]

    async def deliver(self, rig: DeferredRig, envelope: EventEnvelope) -> None:
        """把一条事件交给处理器的执行与作废两个分支（真组合里两者订阅同样的事件）。"""
        await rig.runner.run_branch(envelope)
        await rig.runner.void_branch(envelope)

    async def wait(self, rig: DeferredRig, payload: dict[str, Any] | None = None, *,
                   key: str | None = "k1", name: str = "demo.send",
                   scope: Scope = BUTLER, upload_keys: tuple[str, ...] = ()) -> CommandResult:
        """管家拟一条对外消息（打算久不回就办），停在门前；``upload_keys`` 是这次请求存下的上传。"""
        result = await rig.bus.dispatch(
            scope, name, payload or SEND, origin=Origin.BUTLER_DRAFTED, labels=[OWNER_LABEL],
            idempotency_key=key, on_silence="do", upload_keys=upload_keys)
        assert result.waiting and result.decision_id is not None
        return result

    async def only(self, rig: DeferredRig) -> DeferredCommand:
        """这位主人名下唯一的一份暂存。"""
        found = await rig.store.stale(OWNER, states=ALL, older_than=FAR)
        assert len(found) == 1
        return found[0]

    async def approve(self, rig: DeferredRig, decision_id: str) -> EventEnvelope:
        """主人批准，交回 ``DecisionMade``。"""
        await rig.gate.resolve(OWNER, decision_id, approved=True)
        return await self.last(rig, "DecisionMade")

    # ---- 用例 ----

    async def test_confirm_returns_waiting_and_stores_deferred(self) -> None:
        """停在门前：交回 waiting 与判定号，暂存挂上判定、在等，处理函数没调。"""
        rig = self.rig()
        result = await self.wait(rig)
        assert (result.ok, result.data) == (False, {"wait_until": (T + timedelta(hours=24))
                                                    .isoformat()})
        deferred = await self.only(rig)
        assert (deferred.state, deferred.decision_id, deferred.command) == (
            "waiting", result.decision_id, "demo.send")
        assert deferred.payload == SEND
        assert deferred.actor == BUTLER.actor
        assert rig.handler_calls == []

    async def test_approve_runs_exactly_once(self) -> None:
        """同一条 ``DecisionMade`` 投两次、再并发投两次：处理函数只跑一次，再 resume 交回 already_handled。"""
        rig = self.rig()
        result = await self.wait(rig)
        envelope = await self.approve(rig, cast("str", result.decision_id))
        await self.deliver(rig, envelope)
        await self.deliver(rig, envelope)
        async with anyio.create_task_group() as group:
            group.start_soon(self.deliver, rig, envelope)
            group.start_soon(self.deliver, rig, envelope)
        assert len(rig.handler_calls) == 1
        ctx = rig.handler_calls[0]
        assert (ctx.basis, ctx.deferred, ctx.decision_id, ctx.origin, ctx.idempotency_key) == (
            "owner_said", True, result.decision_id, Origin.BUTLER_DRAFTED, "k1")
        deferred = await self.only(rig)
        assert (deferred.state, deferred.payload) == ("done", None)
        assert await self.outcome(rig, cast("str", result.decision_id)) == "done"
        again = await rig.bus.resume(SYSTEM, deferred.id, decision_id=result.decision_id,
                                     basis="owner_said")
        assert (again.ok, again.reason) == (False, "already_handled")
        assert len(rig.handler_calls) == 1

    async def test_reject_never_runs_and_voids(self) -> None:
        """主人拒绝：处理函数一次都不调，暂存作废、入参清空。"""
        rig = self.rig()
        result = await self.wait(rig)
        await rig.gate.resolve(OWNER, cast("str", result.decision_id), approved=False)
        envelope = await self.last(rig, "DecisionMade")
        await self.deliver(rig, envelope)
        await self.deliver(rig, envelope)
        deferred = await self.only(rig)
        assert (deferred.state, deferred.reason, deferred.payload) == ("void", "rejected", None)
        assert rig.handler_calls == []

    async def test_silence_act_runs_with_basis_silence_rule(self) -> None:
        """久不回到点、按说好的办：处理函数拿到 ``basis == "silence_rule"``、``deferred is True``。"""
        rig = self.rig()
        result = await self.wait(rig)
        await rig.clock.advance(timedelta(hours=24).total_seconds())
        await rig.gate.settle(BUTLER, cast("str", result.decision_id), act=True,
                              reason="你一天没回，按说好的发了")
        await self.deliver(rig, await self.last(rig, "SilenceSettled"))
        assert len(rig.handler_calls) == 1
        assert (rig.handler_calls[0].basis, rig.handler_calls[0].deferred) == (
            "silence_rule", True)
        assert (await self.only(rig)).state == "done"

    async def test_silence_skip_voids(self) -> None:
        """久不回到点、结论是不办：暂存作废，原因 ``silence_skip``。"""
        rig = self.rig()
        result = await self.wait(rig)
        await rig.clock.advance(timedelta(hours=24).total_seconds())
        await rig.gate.settle(BUTLER, cast("str", result.decision_id), act=False,
                              reason="你一天没回，先不发了")
        await self.deliver(rig, await self.last(rig, "SilenceSettled"))
        assert ((await self.only(rig)).state, (await self.only(rig)).reason) == (
            "void", "silence_skip")
        assert rig.handler_calls == []

    async def test_withdraw_voids(self) -> None:
        """管家收回：暂存作废，处理函数不调。"""
        rig = self.rig()
        result = await self.wait(rig)
        await rig.gate.withdraw(BUTLER, cast("str", result.decision_id), reason="老张已经知道了")
        await self.deliver(rig, await self.last(rig, "DecisionWithdrawn"))
        deferred = await self.only(rig)
        assert (deferred.state, deferred.reason) == ("void", "withdrawn")
        assert rig.handler_calls == []

    async def test_same_idempotency_key_while_waiting_returns_same_decision(self) -> None:
        """同一幂等键还在等：交回原判定与原理由，不再写暂存、不再进「等我」。"""
        rig = self.rig()
        first = await self.wait(rig)
        second = await self.wait(rig)
        assert (second.decision_id, second.reason) == (first.decision_id, first.reason)
        assert len(await self.events(rig, "governance.DecisionRequested")) == 1
        await self.only(rig)

    async def test_running_at_restart_becomes_unknown_not_rerun(self) -> None:
        """领走后进程退出：重启记 ``unknown``（暂存与判定），不重跑；再投拍板事件也不跑。"""
        rig = self.rig()
        result = await self.wait(rig)
        envelope = await self.approve(rig, cast("str", result.decision_id))
        deferred = await self.only(rig)
        assert await rig.store.claim(SYSTEM, deferred.id) is not None
        await rig.runner.recover_all()
        after = await self.only(rig)
        assert (after.state, after.reason, after.payload) == ("unknown", "restart", None)
        assert await self.outcome(rig, cast("str", result.decision_id)) == "unknown"
        assert rig.handler_calls == []
        await self.deliver(rig, envelope)
        assert rig.handler_calls == []
        assert await rig.scheduler.pending(SYSTEM, topic=DEFERRED_SWEEP_TOPIC)

    async def test_handler_error_on_oc_records_unknown(self) -> None:
        """对外的处理函数抛错：判定与暂存记 ``unknown``、错误往外抛；再投一次不重发。"""
        rig = self.rig()
        result = await self.wait(rig, {"to": "老张", "text": "boom"})
        envelope = await self.approve(rig, cast("str", result.decision_id))
        with pytest.raises(RuntimeError, match="渠道断了"):
            await rig.runner.run_branch(envelope)
        assert ((await self.only(rig)).state, (await self.only(rig)).reason) == (
            "unknown", "handler_error")
        assert await self.outcome(rig, cast("str", result.decision_id)) == "unknown"
        await self.deliver(rig, envelope)
        assert len(rig.handler_calls) == 1

    async def test_payload_invalid_after_upgrade_records_failed(self) -> None:
        """升级后入参模型多了必填字段：再校验不过，暂存与判定记 ``failed``，处理函数不调。"""
        rig = self.rig()
        result = await self.wait(rig)
        await self.approve(rig, cast("str", result.decision_id))
        deferred = await self.only(rig)
        upgraded = register(InMemoryCommandBus(rig.gate, deferred=rig.store,
                                               clock=lambda: rig.clock.now, seal_key=SealKey(),
                                               v2=True), rig.handler_calls, model=SendInputV2)
        got = await upgraded.resume(SYSTEM, deferred.id, decision_id=result.decision_id,
                                    basis="owner_said")
        assert (got.ok, got.reason) == (False, "payload_invalid")
        after = await self.only(rig)
        assert (after.state, after.reason, after.payload) == ("failed", "payload_invalid", None)
        assert await self.outcome(rig, cast("str", result.decision_id)) == "failed"
        assert rig.handler_calls == []

    async def test_provisional_orphan_swept_after_1h(self) -> None:
        """闸门判定时抛错留下的 ``provisional`` 是孤儿：59 分钟时清理不删，61 分钟时删，并排下一次。"""
        rig = self.rig()
        broken = register(InMemoryCommandBus(cast("Gate", _Broken()), deferred=rig.store,
                                             clock=lambda: rig.clock.now, seal_key=SealKey(),
                                             v2=True), rig.handler_calls)
        with pytest.raises(RuntimeError, match="连不上"):
            await broken.dispatch(BUTLER, "demo.send", SEND, origin=Origin.BUTLER_DRAFTED,
                                  labels=[OWNER_LABEL])
        assert (await self.only(rig)).state == "provisional"
        await rig.clock.advance(timedelta(minutes=59).total_seconds())
        await rig.runner.on_timer(timer_envelope(1))
        assert (await self.only(rig)).state == "provisional"
        await rig.clock.advance(timedelta(minutes=2).total_seconds())
        await rig.runner.on_timer(timer_envelope(2, topic="governance.sweep"))
        assert (await self.only(rig)).state == "provisional"
        await rig.runner.on_timer(timer_envelope(3))
        assert await rig.store.stale(OWNER, states=ALL, older_than=FAR) == []
        timers = await rig.scheduler.pending(SYSTEM, topic=DEFERRED_SWEEP_TOPIC)
        assert [t.at for t in timers] == [T + timedelta(minutes=61, days=1)]

    async def test_claim_from_provisional_when_event_arrives_first(self) -> None:
        """拍板事件先于 ``attach`` 到达（Review Focus 1）：从 provisional 领走执行一次，之后
        ``attach`` 是空操作、不抛，总线照常交回 waiting。"""
        rig = self.rig()
        racing = register(InMemoryCommandBus(cast("Gate", _BeforeAttach(self, rig)),
                                             deferred=rig.store, clock=lambda: rig.clock.now,
                                             seal_key=SealKey(), v2=True), [])
        result = await racing.dispatch(BUTLER, "demo.send", SEND, origin=Origin.BUTLER_DRAFTED,
                                       labels=[OWNER_LABEL], idempotency_key="k1",
                                       on_silence="do")
        assert result.waiting and result.decision_id is not None
        assert len(rig.handler_calls) == 1
        assert rig.handler_calls[0].decision_id == result.decision_id
        deferred = await self.only(rig)
        assert (deferred.state, deferred.decision_id) == ("done", result.decision_id)
        assert await self.outcome(rig, result.decision_id) == "done"

    async def test_v2_off_bus_identical(self) -> None:
        """第二版关着的总线：结果与判定请求同第一版，不写暂存，第二版参数一律不看。"""
        rig = self.rig()
        gate = TableGate(FakeBudget())
        calls: list[CommandContext] = []
        bus = register(InMemoryCommandBus(gate), calls)
        result = await bus.dispatch(BUTLER, "demo.send", SEND, origin=Origin.BUTLER_DRAFTED,
                                    labels=[OWNER_LABEL], idempotency_key="k1",
                                    evidence_ref="msg_1", on_silence="do")
        assert (result.ok, result.data, result.undo, result.waiting, result.receipt_ref) == (
            False, {}, None, False, None)
        assert result.decision_id is not None and result.reason
        (request,) = gate.requests
        assert (request.facts, request.deferral_ref, request.evidence_ref, request.on_silence,
                request.claimed_origin, request.owner_seal) == (None, None, None, None, None, None)
        assert await rig.store.stale(OWNER, states=ALL, older_than=FAR) == []
        assert calls == []

    async def test_void_deletes_upload_keys(self, caplog: pytest.LogCaptureFixture) -> None:
        """作废时删掉暂存里的上传（Review Focus 5）；已经不在的记 WARNING 后继续。"""
        rig = self.rig()
        refs = [await rig.storage.blobs.put(OWNER, f"uploads/{n}.txt", b"x",
                                            content_type="text/plain", label=OWNER_LABEL)
                for n in ("a", "b")]
        for n, ref in enumerate(refs):
            payload = {"to": "老张", "file": {"key": ref.key, "size": ref.size,
                                             "content_type": ref.content_type}}
            await self.wait(rig, payload, key=f"k{n}", name="demo.send_file",
                            upload_keys=(ref.key,))
        waiting = await rig.store.stale(OWNER, states=ALL, older_than=FAR)
        assert sorted(k for d in waiting for k in d.upload_keys) == [r.key for r in refs]
        await rig.storage.blobs.delete(OWNER, refs[1])
        caplog.set_level(logging.WARNING)
        for d in waiting:
            await rig.gate.resolve(OWNER, cast("str", d.decision_id), approved=False)
            await self.deliver(rig, await self.last(rig, "DecisionMade"))
        for ref in refs:
            with pytest.raises(NotFound):
                await rig.storage.blobs.get(OWNER, ref)
        assert refs[1].key in caplog.text
        assert {d.state for d in await rig.store.stale(OWNER, states=ALL, older_than=FAR)} == {
            "void"}
        assert rig.handler_calls == []

    async def test_recover_after_recorded_outcome_keeps_record(
            self, caplog: pytest.LogCaptureFixture) -> None:
        """结果已记、``finish`` 之前退出（Review Focus 2）：重启记 WARNING（含判定号），判定上的
        ``done`` 不动，暂存照样进 ``unknown``，不重跑。"""
        rig = self.rig()
        result = await self.wait(rig)
        decision_id = cast("str", result.decision_id)
        await self.approve(rig, decision_id)
        deferred = await self.only(rig)
        assert await rig.store.claim(SYSTEM, deferred.id) is not None
        await rig.gate.record(BUTLER, decision_id, outcome="done", receipt_ref="rcp_1")
        caplog.set_level(logging.WARNING)
        await rig.runner.recover_all()
        assert decision_id in caplog.text
        assert await self.outcome(rig, decision_id) == "done"
        after = await self.only(rig)
        assert (after.state, after.reason) == ("unknown", "restart")
        assert rig.handler_calls == []

    async def test_recover_after_unknown_recorded_before_finish(self) -> None:
        """处理函数抛错、判定上已记 ``unknown``、暂存 ``finish`` 前退出：重启不抛，暂存进 ``unknown``、
        不重跑（再记一次 ``unknown`` 是空操作）。"""
        rig = self.rig()
        result = await self.wait(rig)
        decision_id = cast("str", result.decision_id)
        await self.approve(rig, decision_id)
        deferred = await self.only(rig)
        assert await rig.store.claim(SYSTEM, deferred.id) is not None
        await rig.gate.record(BUTLER, decision_id, outcome="unknown", receipt_ref=None)
        await rig.runner.recover_all()
        after = await self.only(rig)
        assert (after.state, after.reason) == ("unknown", "restart")
        assert await self.outcome(rig, decision_id) == "unknown"
        assert rig.handler_calls == []

    async def test_same_key_concurrent_dispatch_one_deferral(self) -> None:
        """同一幂等键两个请求并发：恰好一份暂存、一次判定、一次「等我」；另一个交回原判定或「正在处理」。"""
        rig = self.rig()
        bus = register(InMemoryCommandBus(rig.gate, deferred=cast("DeferredStore",
                                                                  _Yielding(rig.store)),
                                          clock=lambda: rig.clock.now, seal_key=SealKey(),
                                          v2=True, blobs=lambda: rig.storage.blobs),
                       rig.handler_calls)

        async def send() -> CommandResult:
            """管家拟的同一条对外消息。"""
            return await bus.dispatch(BUTLER, "demo.send", SEND, origin=Origin.BUTLER_DRAFTED,
                                      labels=[OWNER_LABEL], idempotency_key="k1",
                                      on_silence="do")

        first, second = await asyncio.gather(send(), send())
        await self.only(rig)
        assert len(await self.events(rig, "governance.GateDecided")) == 1
        assert len(await self.events(rig, "governance.DecisionRequested")) == 1
        waiting = [r for r in (first, second) if r.waiting]
        assert waiting and all(r.decision_id == waiting[0].decision_id for r in waiting)
        others = [r for r in (first, second) if not r.waiting]
        assert all(r.reason == BUSY_REASON for r in others)
        assert rig.handler_calls == []

    async def test_sweep_prunes_ended_key_slots(self) -> None:
        """每日清扫顺带删掉指向已终了（或已删掉）暂存的幂等键占位；还在等的那件的占位留着。"""
        rig = self.rig()
        ran = await self.wait(rig, key="k1")
        await self.wait(rig, key="k2")
        await self.deliver(rig, await self.approve(rig, cast("str", ran.decision_id)))
        page = await rig.storage.documents.query(OWNER, KEY_COLLECTION, limit=10)
        assert len(page.items) == 2
        await rig.runner.on_timer(timer_envelope(1))
        page = await rig.storage.documents.query(OWNER, KEY_COLLECTION, limit=10)
        live = {d.id for d in await rig.store.stale(OWNER, states={"waiting"}, older_than=FAR)}
        assert {doc.body["deferral_id"] for doc in page.items} == live

    async def test_resume_runs_in_original_compartment(self) -> None:
        """组织隔间里发起的命令：暂存记下隔间，批准后处理函数拿到的作用域仍是那个隔间（红线 2）。"""
        rig = self.rig()
        realm = Scope(OWNER.owner_id, Compartment("realm", "rlm_1"), BUTLER.actor)
        result = await self.wait(rig, scope=realm)
        assert (await self.only(rig)).compartment == realm.compartment
        await self.deliver(rig, await self.approve(rig, cast("str", result.decision_id)))
        assert rig.handler_scopes == [realm]
        assert (await self.only(rig)).state == "done"

    async def test_orphan_sweep_deletes_upload_keys(self) -> None:
        """清孤儿时与作废同一路径删它的上传。"""
        rig = self.rig()
        ref = await rig.storage.blobs.put(OWNER, "uploads/orphan.txt", b"x",
                                          content_type="text/plain", label=OWNER_LABEL)
        broken = register(InMemoryCommandBus(cast("Gate", _Broken()), deferred=rig.store,
                                             clock=lambda: rig.clock.now, seal_key=SealKey(),
                                             v2=True), rig.handler_calls)
        payload = {"to": "老张", "file": {"key": ref.key, "size": ref.size,
                                         "content_type": ref.content_type}}
        with pytest.raises(RuntimeError, match="连不上"):
            await broken.dispatch(BUTLER, "demo.send_file", payload,
                                  origin=Origin.BUTLER_DRAFTED, labels=[OWNER_LABEL],
                                  upload_keys=(ref.key,))
        assert (await self.only(rig)).upload_keys == (ref.key,)
        await rig.clock.advance(timedelta(minutes=61).total_seconds())
        await rig.runner.on_timer(timer_envelope(1))
        assert await rig.store.stale(OWNER, states=ALL, older_than=FAR) == []
        with pytest.raises(NotFound):
            await rig.storage.blobs.get(OWNER, ref)

    async def _blob(self, rig: DeferredRig, name: str) -> BlobRef:
        """在主人 A 名下存一个上传。"""
        return await rig.storage.blobs.put(OWNER, f"uploads/{name}", b"x",
                                           content_type="text/plain", label=OWNER_LABEL)

    async def test_withdraw_keeps_old_upload_referenced_by_payload(self) -> None:
        """入参引用主人旧的上传、这次请求没存下任何文件：收回作废后那份旧上传仍在（不借旧键删文件）。"""
        rig = self.rig()
        ref = await self._blob(rig, "precious")
        payload = {"to": "老张", "file": {"key": ref.key, "size": ref.size,
                                         "content_type": ref.content_type}}
        result = await self.wait(rig, payload, name="demo.send_file")
        assert (await self.only(rig)).upload_keys == ()
        await rig.gate.withdraw(BUTLER, cast("str", result.decision_id), reason="不用了")
        await self.deliver(rig, await self.last(rig, "DecisionWithdrawn"))
        assert (await self.only(rig)).state == "void"
        assert await rig.storage.blobs.get(OWNER, ref) == b"x"

    async def test_upload_keys_must_be_under_uploads(self) -> None:
        """这次请求存下的上传键只认 ``uploads/`` 下、不含 ``..`` 段的；别的抛 ``ValueError``、不写暂存。"""
        rig = self.rig()
        for bad in ("vault/a.txt", "uploads/../vault/a.txt", "uploads/x/../../y"):
            with pytest.raises(ValueError, match="上传"):
                await self.wait(rig, upload_keys=(bad,))
        assert await rig.store.stale(OWNER, states=ALL, older_than=FAR) == []

    async def test_same_key_while_waiting_deletes_new_uploads(self) -> None:
        """同一幂等键还在等：交回原判定，这次新存的上传删掉（不留孤儿），原来那份留着。"""
        rig = self.rig()
        first_ref = await self._blob(rig, "first.txt")
        again_ref = await self._blob(rig, "again.txt")
        first = await self.wait(rig, upload_keys=(first_ref.key,))
        again = await self.wait(rig, upload_keys=(again_ref.key,))
        assert again.decision_id == first.decision_id
        assert (await self.only(rig)).upload_keys == (first_ref.key,)
        assert await rig.storage.blobs.get(OWNER, first_ref) == b"x"
        with pytest.raises(NotFound):
            await rig.storage.blobs.get(OWNER, again_ref)

    async def test_same_key_other_matter_refused(self) -> None:
        """同一幂等键被另一件在等的事占着（命令、隔间或执行者对不上）：按冲突拒，不交回别人的判定号。"""
        rig = self.rig()
        await self.wait(rig)
        realm = Scope(OWNER.owner_id, Compartment("realm", "rlm_1"), BUTLER.actor)
        artisan = OWNER.as_actor(Actor("artisan", "art_1"))
        ref = await self._blob(rig, "f.txt")
        file_payload = {"to": "老张", "file": {"key": ref.key, "size": ref.size,
                                              "content_type": ref.content_type}}
        cases: list[tuple[Scope, str, dict[str, Any]]] = [
            (BUTLER, "demo.send_file", file_payload), (realm, "demo.send", SEND),
            (artisan, "demo.send", SEND)]
        for scope, name, payload in cases:
            result = await rig.bus.dispatch(scope, name, payload, origin=Origin.BUTLER_DRAFTED,
                                            labels=[OWNER_LABEL], idempotency_key="k1")
            assert (result.ok, result.waiting, result.decision_id) == (False, False, None)
            assert result.reason is not None and "幂等键" in result.reason
        await self.only(rig)

    async def test_realm_label_survives_system_scope_writes(self) -> None:
        """组织隔间的暂存：系统作用域领走、记终态、作废、重启恢复之后，文档标签仍在那个隔间。"""
        rig = self.rig()
        realm = Scope(OWNER.owner_id, Compartment("realm", "rlm_1"), BUTLER.actor)
        ran = await self.wait(rig, scope=realm, key="k1")
        stuck = await self.wait(rig, scope=realm, key="k2")
        dropped = await self.wait(rig, scope=realm, key="k3")
        await self.deliver(rig, await self.approve(rig, cast("str", ran.decision_id)))
        await self.approve(rig, cast("str", stuck.decision_id))
        by_decision = {d.decision_id: d for d in
                       await rig.store.stale(OWNER, states=ALL, older_than=FAR)}
        assert await rig.store.claim(SYSTEM, by_decision[stuck.decision_id].id) is not None
        await rig.runner.recover_all()
        await rig.gate.withdraw(BUTLER, cast("str", dropped.decision_id), reason="不用了")
        await self.deliver(rig, await self.last(rig, "DecisionWithdrawn"))
        states = set()
        for d in await rig.store.stale(OWNER, states=ALL, older_than=FAR):
            doc = await rig.storage.documents.get(OWNER, COLLECTION, d.id)
            assert doc is not None and doc.label.compartment == realm.compartment
            states.add(d.state)
        assert states == {"done", "unknown", "void"}
