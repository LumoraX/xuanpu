"""命令总线的第二版派发（W3-0 契约稿第 3.4、4.1 节；开工前收口 C21–C25、C29–C30，开工前评审 R3）。

示例命令 ``demo.send`` 是对外发送（``OUTWARD``、``target_field="to"``），``facts`` 钩子从入参算出
对方、正文与拟稿号；``demo.note`` 是主人自己地盘里的命令（``OWNER_DOMAIN``）。闸门用第二版表的
``TableGate``，暂存用内存存储上的 ``DocumentDeferredStore``。
"""

from __future__ import annotations

import base64
import dataclasses
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, cast

import httpx
import pytest
from pydantic import BaseModel, ConfigDict, Field

from server.api import create_app
from server.api.v2.forms import result_json
from server.composition import compose_all
from server.kernel.commands import (
    BUSY_REASON,
    CommandBus,
    CommandContext,
    CommandResult,
    CommandSpec,
    InMemoryCommandBus,
)
from server.kernel.commands_deferred import COLLECTION, DeferredState, DocumentDeferredStore
from server.kernel.config import ServerConfig
from server.kernel.errors import InvalidRequestError
from server.kernel.forms import form_from_model
from server.kernel.gate.policy import R2_REASON, R3_REASON, R10_REASON, R12_REASON
from server.kernel.gate.ports import (
    Counterparty,
    EffectClass,
    GateDecision,
    GateFacts,
    GrantMatch,
    Origin,
    SilencePlan,
)
from server.kernel.gate.seal import SealKey
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL, Actor
from server.kernel.storage.memory import MemoryStorage
from server.kernel.storage.ports import BlobRef, Storage
from tests.fakes.gate import R5_REASON, FakeGrants, FakeOwnerWords, FakeSilence, TableGate
from tests.fakes.models import FakeBudget
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from server.kernel.gate.ports import GateRequest, OwnerWords
    from server.kernel.scope import Scope

T = datetime(2026, 12, 3, 9, 0, tzinfo=UTC)
OWNER = scope_for("own_a")
BUTLER = OWNER.as_actor(Actor("butler", "butler"))
ARTISAN = OWNER.as_actor(Actor("artisan", "art_1"))
ALL: set[DeferredState] = {"provisional", "waiting", "running", "done", "failed", "unknown",
                           "void"}
FAR = T + timedelta(days=1)


def _label(zh: str, en: str) -> Any:
    """表单字段的中英文案。"""
    return {"label": {"zh": zh, "en": en}}


class SendInput(BaseModel):
    """示例对外发送的入参。"""

    model_config = ConfigDict(extra="forbid")

    to: str = Field(json_schema_extra=_label("发给", "To"))
    text: str = Field(json_schema_extra=_label("内容", "Text"))


class FileSendInput(BaseModel):
    """带文件的示例对外发送。"""

    model_config = ConfigDict(extra="forbid")

    to: str = Field(json_schema_extra=_label("发给", "To"))
    file: BlobRef = Field(json_schema_extra=_label("文件", "File"))


class NoteInput(BaseModel):
    """主人地盘里的示例命令。"""

    model_config = ConfigDict(extra="forbid")

    text: str = Field(json_schema_extra=_label("内容", "Text"))


@dataclass
class Rig:
    """一套总线、闸门、暂存与处理函数的调用记录。"""

    bus: InMemoryCommandBus
    gate: TableGate
    store: DocumentDeferredStore
    key: SealKey
    calls: list[CommandContext] = field(default_factory=list)
    carried: tuple[Any, ...] = ()
    receipt: str | None = None

    async def deferrals(self) -> list[Any]:
        """这位主人名下的全部暂存。"""
        return await self.store.stale(OWNER, states=ALL, older_than=FAR)


def _commands(rig: Rig) -> list[CommandSpec]:
    """示例命令：一条对外发送、一条带文件的对外发送、一条主人地盘里的。"""

    async def send(scope: Scope, model: BaseModel, ctx: CommandContext) -> CommandResult:
        """记下上下文，办成。"""
        rig.calls.append(ctx)
        return CommandResult(ok=True, data={"sent": True}, receipt_ref=rig.receipt)

    async def facts(scope: Scope, model: BaseModel) -> GateFacts:
        """从入参算事实；``to == "bad"`` 时说缺拟稿。"""
        to = cast("SendInput | FileSendInput", model).to
        if to == "bad":
            raise InvalidRequestError("缺 draft_id")
        text = getattr(model, "text", "附件")
        return GateFacts(counterparty=(Counterparty("c:" + to, to),), content=(text,),
                         channel="message", draft_ref="drf_1",
                         carried_labels=rig.carried)

    async def note(scope: Scope, model: BaseModel, ctx: CommandContext) -> CommandResult:
        """记下上下文，办成（不改东西）。"""
        rig.calls.append(ctx)
        return CommandResult(ok=True, data={})

    title = {"zh": "发消息", "en": "Send"}
    return [
        CommandSpec(name="demo.send", input_model=SendInput, handler=send,
                    form=form_from_model(SendInput, section="matters"),
                    effect=EffectClass.OUTWARD, title=title, change="create",
                    target_field="to", facts=facts),
        CommandSpec(name="demo.send_file", input_model=FileSendInput, handler=send,
                    form=form_from_model(FileSendInput, section="files"),
                    effect=EffectClass.OUTWARD, title=title, change="create",
                    target_field="to", facts=facts),
        CommandSpec(name="demo.note", input_model=NoteInput, handler=note,
                    form=form_from_model(NoteInput, section="matters"),
                    effect=EffectClass.OWNER_DOMAIN, title={"zh": "记一笔", "en": "Note"},
                    change="none"),
    ]


def make_rig(*, v2: bool = True, owner_words: OwnerWords | None = None,
             grants: FakeGrants | None = None, silence: FakeSilence | None = None,
             storage: Storage | None = None) -> Rig:
    """造一套；``v2=False`` 是第一版总线与第一版表。"""
    key = SealKey()
    clock = lambda: T  # noqa: E731
    store_storage = storage or MemoryStorage(clock=clock)
    store = DocumentDeferredStore(lambda: store_storage, clock=clock)
    if v2:
        gate = TableGate(FakeBudget(), table="v2", clock=clock, seal_key=key,
                         grants=grants, silence=silence)
        bus = InMemoryCommandBus(gate, deferred=store, owner_words=owner_words, clock=clock,
                                 seal_key=key, v2=True)
    else:
        gate = TableGate(FakeBudget())
        bus = InMemoryCommandBus(gate)
    rig = Rig(bus, gate, store, key)
    for spec in _commands(rig):
        bus.register(spec)
    return rig


SEND = {"to": "老张", "text": "我晚十分钟到"}


async def test_v1_bus_identical() -> None:
    """第一版总线：结果逐字段同改动前，判定请求不带第二版的东西（新参数一律不看）。"""
    rig = make_rig(v2=False)
    owner = await rig.bus.dispatch(OWNER, "demo.note", {"text": "x"})
    assert dataclasses.asdict(owner) == {"ok": True, "data": {}, "undo": None,
                                         "decision_id": None, "reason": None,
                                         "waiting": False, "receipt_ref": None}
    butler = await rig.bus.dispatch(BUTLER, "demo.send", SEND, origin=Origin.OWNER_SAID,
                                    labels=[OWNER_LABEL], evidence_ref="msg_1",
                                    on_silence="do")
    assert (butler.ok, butler.data, butler.undo, butler.reason, butler.waiting,
            butler.receipt_ref) == (False, {}, None, R5_REASON, False, None)
    assert butler.decision_id is not None
    for request in rig.gate.requests:
        assert (request.facts, request.deferral_ref, request.evidence_ref, request.on_silence,
                request.claimed_origin, request.owner_seal) == (None, None, None, None, None, None)
    assert rig.gate.requests[1].origin == Origin.OWNER_SAID
    assert rig.calls[0] == CommandContext((OWNER_LABEL,), Origin.OWNER_SAID,
                                          rig.calls[0].decision_id, None)
    assert await rig.deferrals() == []


async def test_v2_owner_domain_untouched() -> None:
    """第二版下主人地盘的命令不写暂存，处理函数拿到的新字段是缺省，R3 理由逐字。"""
    rig = make_rig()
    for scope, origin in ((OWNER, None), (BUTLER, Origin.BUTLER_DRAFTED)):
        result = await rig.bus.dispatch(scope, "demo.note", {"text": "x"}, origin=origin,
                                        labels=[OWNER_LABEL])
        assert result.ok and not result.waiting
    assert await rig.deferrals() == []
    for ctx in rig.calls:
        assert (ctx.basis, ctx.grant_id, ctx.deferred) == (None, None, False)
    request = rig.gate.requests[0]
    assert request.deferral_ref is None
    decision = await rig.gate.decide(request)
    assert decision.reason == R3_REASON


async def test_facts_hook_invalid_request() -> None:
    """事实钩子抛 InvalidRequestError：ok=False 带它的话，不过闸、不写暂存。"""
    rig = make_rig()
    result = await rig.bus.dispatch(BUTLER, "demo.send", {"to": "bad", "text": "x"},
                                    origin=Origin.BUTLER_DRAFTED, labels=[OWNER_LABEL])
    assert (result.ok, result.reason, result.data) == (False, "缺 draft_id", {})
    assert rig.gate.requests == []
    assert await rig.deferrals() == []


async def test_carried_labels_make_tainted() -> None:
    """被发送的东西自带外来标签：并进 input_labels，判 R12 且不给 wait_until。"""
    silence = FakeSilence(SilencePlan(T + timedelta(hours=24), None))
    rig = make_rig(silence=silence)
    rig.carried = (EXTERNAL_LABEL,)
    result = await rig.bus.dispatch(BUTLER, "demo.send", SEND, origin=Origin.BUTLER_DRAFTED,
                                    labels=[OWNER_LABEL], on_silence="do")
    request = rig.gate.requests[0]
    assert request.input_labels == (OWNER_LABEL, EXTERNAL_LABEL)
    assert result.waiting and "wait_until" not in result.data
    [deferred] = await rig.deferrals()
    assert deferred.labels == (OWNER_LABEL, EXTERNAL_LABEL)


async def test_wait_until_in_data_when_can_wait() -> None:
    """能等时 confirm 的 data 带 wait_until 的 ISO 字串。"""
    wait = T + timedelta(hours=24)
    rig = make_rig(silence=FakeSilence(SilencePlan(wait, None)))
    result = await rig.bus.dispatch(BUTLER, "demo.send", SEND, origin=Origin.BUTLER_DRAFTED,
                                    labels=[OWNER_LABEL], on_silence="do")
    assert result.data == {"draft_ref": "drf_1", "wait_until": wait.isoformat()}


@pytest.mark.parametrize("case", ["no_evidence", "no_owner_words", "vouch_false"])
async def test_demotions(case: str) -> None:
    """管家声称主人说的却核不上：降成管家拟的，记下声称的来源，不盖戳。"""
    words = None if case == "no_owner_words" else FakeOwnerWords(vouch=case != "vouch_false")
    rig = make_rig(owner_words=words)
    evidence = None if case == "no_evidence" else "msg_1"
    result = await rig.bus.dispatch(BUTLER, "demo.send", SEND, origin=Origin.OWNER_SAID,
                                    labels=[OWNER_LABEL], evidence_ref=evidence)
    request = rig.gate.requests[0]
    assert (request.origin, request.claimed_origin, request.owner_seal) == (
        Origin.BUTLER_DRAFTED, Origin.OWNER_SAID, None)
    assert result.waiting and rig.calls == []


async def test_artisan_owner_said_demoted() -> None:
    """匠人声称主人说的，核得上也降级、不盖戳。"""
    words = FakeOwnerWords(vouch=True)
    rig = make_rig(owner_words=words)
    await rig.bus.dispatch(ARTISAN, "demo.send", SEND, origin=Origin.OWNER_SAID,
                           labels=[OWNER_LABEL], evidence_ref="msg_1")
    request = rig.gate.requests[0]
    assert (request.origin, request.claimed_origin, request.owner_seal) == (
        Origin.BUTLER_DRAFTED, Origin.OWNER_SAID, None)
    assert words.calls == []


async def test_vouched_butler_sealed_and_r10() -> None:
    """管家 + 核过：不降级、盖了戳（验得过）、R10 放行，处理函数拿到依据 owner_said。"""
    rig = make_rig(owner_words=FakeOwnerWords(vouch=True))
    result = await rig.bus.dispatch(BUTLER, "demo.send", SEND, origin=Origin.OWNER_SAID,
                                    labels=[OWNER_LABEL], evidence_ref="msg_1")
    request = rig.gate.requests[0]
    assert (request.origin, request.claimed_origin) == (Origin.OWNER_SAID, None)
    assert request.deferral_ref is not None and request.deferral_ref.startswith("dfr_")
    assert rig.key.verify(request)
    assert result.ok and result.data == {"sent": True}
    [ctx] = rig.calls
    assert (ctx.basis, ctx.grant_id, ctx.deferred, ctx.origin) == (
        "owner_said", None, False, Origin.OWNER_SAID)
    assert await rig.deferrals() == []


async def test_bus_seal_is_what_gate_trusts() -> None:
    """闸门只认同一把钥匙对这份请求盖的戳：去掉戳、换一把钥匙的闸门，都落到 R12。"""
    rig = make_rig(owner_words=FakeOwnerWords(vouch=True))
    await rig.bus.dispatch(BUTLER, "demo.send", SEND, origin=Origin.OWNER_SAID,
                           labels=[OWNER_LABEL], evidence_ref="msg_1")
    sealed: GateRequest = rig.gate.requests[0]
    assert (await rig.gate.decide(sealed)).reason == R10_REASON
    stripped = await rig.gate.decide(replace(sealed, owner_seal=None))
    assert (stripped.verdict, stripped.reason) == ("confirm", R12_REASON)
    other = TableGate(FakeBudget(), table="v2", clock=lambda: T, seal_key=SealKey())
    foreign: GateDecision = await other.decide(sealed)
    assert (foreign.verdict, foreign.reason) == ("confirm", R12_REASON)


async def test_no_demotion_when_not_oc() -> None:
    """不是 OC 的命令：来源一字不动。"""
    words = FakeOwnerWords(vouch=False)
    rig = make_rig(owner_words=words)
    await rig.bus.dispatch(BUTLER, "demo.note", {"text": "x"}, origin=Origin.OWNER_SAID,
                           labels=[OWNER_LABEL])
    request = rig.gate.requests[0]
    assert (request.origin, request.claimed_origin, request.owner_seal) == (
        Origin.OWNER_SAID, None, None)
    assert words.calls == []


async def test_confirm_returns_waiting() -> None:
    """管家拟的：停在门前，data 只有拟稿号，暂存挂上判定号与理由。"""
    rig = make_rig()
    result = await rig.bus.dispatch(BUTLER, "demo.send", SEND, origin=Origin.BUTLER_DRAFTED,
                                    labels=[OWNER_LABEL], idempotency_key="k1",
                                    evidence_ref="msg_1")
    assert (result.ok, result.waiting, result.data, result.reason) == (
        False, True, {"draft_ref": "drf_1"}, R12_REASON)
    deferral_ref = rig.gate.requests[0].deferral_ref
    assert deferral_ref is not None
    deferred = await rig.store.get(BUTLER, deferral_ref)
    assert deferred is not None
    assert (deferred.state, deferred.decision_id, deferred.decision_reason) == (
        "waiting", result.decision_id, R12_REASON)
    assert (deferred.payload, deferred.actor, deferred.evidence_ref, deferred.idempotency_key) \
        == (SEND, BUTLER.actor, "msg_1", "k1")
    assert rig.calls == []


async def test_same_key_while_waiting() -> None:
    """同一幂等键还在等：交回同一判定、不再过闸。"""
    rig = make_rig()
    first = await rig.bus.dispatch(BUTLER, "demo.send", SEND, origin=Origin.BUTLER_DRAFTED,
                                   labels=[OWNER_LABEL], idempotency_key="k1")
    again = await rig.bus.dispatch(BUTLER, "demo.send", SEND, origin=Origin.BUTLER_DRAFTED,
                                   labels=[OWNER_LABEL], idempotency_key="k1")
    assert (again.ok, again.waiting, again.decision_id, again.reason) == (
        False, True, first.decision_id, R12_REASON)
    assert len(rig.gate.requests) == 1
    assert len(await rig.deferrals()) == 1


async def test_allow_drops_provisional() -> None:
    """长期授权放行：暂存删掉，处理函数跑一次，拿到依据与授权号；回执交给留痕。"""
    rig = make_rig(grants=FakeGrants(GrantMatch("grt_1", "老张的消息可以直接回")))
    rig.receipt = "rcp_1"
    result = await rig.bus.dispatch(BUTLER, "demo.send", SEND, origin=Origin.BUTLER_DRAFTED,
                                    labels=[OWNER_LABEL])
    assert result.ok and result.receipt_ref == "rcp_1"
    assert await rig.deferrals() == []
    [ctx] = rig.calls
    assert (ctx.basis, ctx.grant_id, ctx.deferred) == ("grant", "grt_1", False)
    assert rig.gate.decisions[ctx.decision_id].receipt_ref == "rcp_1"


async def test_deny_drops_provisional() -> None:
    """只由外面读来的内容引出：R2 拒绝，暂存删掉。"""
    rig = make_rig()
    result = await rig.bus.dispatch(BUTLER, "demo.send", SEND,
                                    origin=Origin.EXTERNAL_DERIVED, labels=[EXTERNAL_LABEL])
    assert (result.ok, result.waiting, result.reason) == (False, False, R2_REASON)
    assert rig.gate.requests[0].deferral_ref is not None
    assert await rig.deferrals() == []


async def test_v2_requires_deferred_and_clock() -> None:
    """第二版总线缺暂存、时钟或钥匙：ValueError。"""
    gate = TableGate(FakeBudget())
    with pytest.raises(ValueError, match="第二版"):
        InMemoryCommandBus(gate, v2=True)
    store = DocumentDeferredStore(MemoryStorage, clock=lambda: T)
    with pytest.raises(ValueError, match="第二版"):
        InMemoryCommandBus(gate, deferred=store, clock=lambda: T, v2=True)


def test_result_json_keys() -> None:
    """第一版结果的响应体键不变；waiting、receipt_ref 有值才出。"""
    assert set(result_json(CommandResult(ok=True, data={}))) == {
        "ok", "data", "undo", "decision_id", "reason"}
    waiting = result_json(CommandResult(ok=False, data={}, decision_id="d", waiting=True))
    assert waiting["waiting"] is True and "receipt_ref" not in waiting
    receipt = result_json(CommandResult(ok=True, data={}, receipt_ref="r1"))
    assert receipt["receipt_ref"] == "r1" and "waiting" not in receipt


class ConfirmGate(TableGate):
    """主人本人的命令也停在门前（只为验证 HTTP 层：停在门前时不删上传）。"""

    async def decide(self, request: GateRequest) -> GateDecision:
        """记下请求，一律 confirm。"""
        self.requests.append(request)
        return GateDecision("confirm", R12_REASON, f"dec_{len(self.requests)}")


@pytest.fixture
async def waiting_client(world: Any) -> AsyncIterator[httpx.AsyncClient]:
    """第二版总线接在应用上，闸门一律 confirm。"""
    holder: dict[str, Any] = {}
    store = DocumentDeferredStore(lambda: holder["composer"].port(Storage), clock=lambda: T)
    gate = ConfirmGate(FakeBudget())
    bus = InMemoryCommandBus(gate, deferred=store, clock=lambda: T, seal_key=SealKey(), v2=True,
                             blobs=lambda: holder["composer"].port(Storage).blobs)
    rig = Rig(bus, gate, store, SealKey())
    for spec in _commands(rig):
        bus.register(spec)
    key = base64.b64encode(b"k" * 32).decode()
    config = ServerConfig.model_validate({
        "data_dir": "/var/lib/xuanpu", "root_key_hash": "a" * 64, "master_keys": {"k1": key},
        "primary_master_key": "k1", "v1": {"enabled": True, "test_auth": True}})
    composer = compose_all(config, modules=["tests.fakes.composition"],
                           overrides={CommandBus: bus})
    holder["composer"] = composer
    transport = httpx.ASGITransport(app=create_app(world.platform, composer=composer))
    async with httpx.AsyncClient(transport=transport, base_url="http://xuanpu") as http:
        http.composer = composer  # type: ignore[attr-defined]
        http.rig = rig  # type: ignore[attr-defined]
        yield http


async def test_waiting_keeps_uploads(waiting_client: httpx.AsyncClient) -> None:
    """停在门前：这次上传的文件不删，暂存记着它的 key（门后执行还要用）。"""
    response = await waiting_client.post(
        "/v2/commands/demo.send_file", headers={"X-Test-Owner": "own_a"},
        data={"to": "老张"}, files={"file": ("a.txt", b"hi")})
    body = response.json()
    assert response.status_code == 200 and body["waiting"] is True and body["ok"] is False
    rig: Rig = waiting_client.rig  # type: ignore[attr-defined]
    [deferred] = await rig.deferrals()
    [key] = deferred.upload_keys
    assert key.startswith("uploads/")
    storage = waiting_client.composer.port(Storage)  # type: ignore[attr-defined]
    ref = BlobRef(key, 2, "text/plain")
    assert await storage.blobs.get(OWNER, ref) == b"hi"


@pytest.mark.parametrize("state", ["provisional", "running"])
async def test_same_key_busy_form_discards_upload_once(
        waiting_client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, state: str) -> None:
    """同一幂等键的同一件事还在过闸或在执行时再交带上传的表单：200、理由是 ``BUSY_REASON``，
    这次的上传恰好删一次（由 HTTP 层按「没办成」删，总线不删），先前那份上传不动。"""
    rig: Rig = waiting_client.rig  # type: ignore[attr-defined]
    storage = cast("Storage", waiting_client.composer.port(Storage))  # type: ignore[attr-defined]
    headers = {"X-Test-Owner": "own_a", "Idempotency-Key": "k1"}
    first = await waiting_client.post("/v2/commands/demo.send_file", headers=headers,
                                      data={"to": "老张"}, files={"file": ("a.txt", b"hi")})
    assert first.json()["waiting"] is True
    [deferred] = await rig.deferrals()
    if state == "running":
        assert await rig.store.claim(OWNER, deferred.id) is not None
    else:
        # 退回还没挂上判定的样子：直接把文档的状态改回 provisional
        doc = await storage.documents.get(OWNER, COLLECTION, deferred.id)
        assert doc is not None
        async with storage.unit_of_work(OWNER) as uow:
            await uow.documents.put(OWNER, COLLECTION, deferred.id,
                                    {**doc.body, "state": "provisional", "decision_id": None},
                                    label=doc.label, expected_version=doc.version)
    deleted: list[str] = []
    real_delete = storage.blobs.delete

    async def counting(scope: Any, ref: BlobRef) -> None:
        """记下删了哪个键再真删。"""
        deleted.append(ref.key)
        await real_delete(scope, ref)

    monkeypatch.setattr(storage.blobs, "delete", counting)
    again = await waiting_client.post("/v2/commands/demo.send_file", headers=headers,
                                      data={"to": "老张"}, files={"file": ("b.txt", b"yo")})
    body = again.json()
    assert again.status_code == 200
    assert (body["ok"], body.get("waiting"), body["reason"]) == (False, None, BUSY_REASON)
    assert len(deleted) == 1 and deleted[0] not in deferred.upload_keys
    left = [b.ref.key for b in await storage.stored_blobs(OWNER)]
    assert left == list(deferred.upload_keys)
