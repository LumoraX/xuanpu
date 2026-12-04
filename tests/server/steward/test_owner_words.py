"""「主人说的」的真实现：``StewardOwnerWords`` 过 ``OwnerWordsContract``；``origin_for``、
``ButlerActions`` 的第二版加法（W3-0 契约稿第 3.4 节第 3、4 条）。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from server.contexts.steward.adapters.documents import StewardDocuments
from server.contexts.steward.application.acting import (
    ButlerActions,
    StewardOwnerWords,
    ToolCatalog,
    origin_for,
)
from server.kernel.commands import CommandResult, InMemoryCommandBus
from server.kernel.commands_deferred import DocumentDeferredStore
from server.kernel.gate.ports import EffectClass, Origin
from server.kernel.gate.seal import SealKey
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL
from server.kernel.storage.memory import MemoryStorage
from tests.contracts.owner_words_suite import OWNER, OwnerWordsContract, T
from tests.fakes.gate import TableGate
from tests.fakes.models import FakeBudget

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from server.contexts.steward.domain.messages import Message
    from server.kernel.commands import CommandBus
    from server.kernel.connectors.outbound import OutboundDirectory
    from server.kernel.gate.ports import OwnerWords
    from server.kernel.scope import Scope


class _SeededDocuments(StewardDocuments):
    """第一次读消息前把给定的消息写进主人 A 的对话（钩子是同步的，写入要异步）。"""

    def __init__(self, messages: Sequence[Message]) -> None:
        """记下要写的消息，存储用内存的。"""
        storage = MemoryStorage(clock=lambda: T)
        super().__init__(lambda: storage, clock=lambda: T)
        self._pending = list(messages)

    async def get_message(self, scope: Scope, message_id: str) -> Message | None:
        """先把没写的写进去，再读。"""
        while self._pending:
            await self.append_message(OWNER, self._pending.pop(0))
        return await super().get_message(scope, message_id)


class TestStewardOwnerWords(OwnerWordsContract):
    """``StewardOwnerWords``：管家文档 + 内存存储。"""

    def make_owner_words(self, *, messages: Sequence[Message],
                         directory: OutboundDirectory | None) -> OwnerWords:
        """消息经 ``append_message`` 写入；目录原样给。"""
        return StewardOwnerWords(docs=_SeededDocuments(messages), directory=lambda: directory)

    def make_bus(self, owner_words: OwnerWords | None) -> tuple[CommandBus, TableGate]:
        """第二版总线与 ``TableGate``，共用一把钥匙。"""
        key = SealKey()
        clock = lambda: T  # noqa: E731
        storage = MemoryStorage(clock=clock)
        gate = TableGate(FakeBudget(), table="v2", clock=clock, seal_key=key)
        bus = InMemoryCommandBus(gate, deferred=DocumentDeferredStore(lambda: storage, clock=clock),
                                 owner_words=owner_words, clock=clock, seal_key=key, v2=True)
        return bus, gate


# ---- origin_for ----

OUT = EffectClass.OUTWARD
PAYLOAD = {"text": "老张，我晚十分钟到"}


def test_origin_v2_oc() -> None:
    """第二版 OC：外来无原话 → 外来引出；有原话有证据无外来 → 主人说的；有原话有外来 → 管家拟的。"""
    assert origin_for(OUT, [EXTERNAL_LABEL], PAYLOAD, owner_text=None, v2=True) \
        == Origin.EXTERNAL_DERIVED
    assert origin_for(OUT, [OWNER_LABEL], PAYLOAD, owner_text="跟老张说一声我晚十分钟到",
                      v2=True, evidence_ref="msg_1") == Origin.OWNER_SAID
    assert origin_for(EffectClass.COMMITMENT, [OWNER_LABEL], PAYLOAD, owner_text="好",
                      v2=True, evidence_ref="msg_1") == Origin.OWNER_SAID
    assert origin_for(OUT, [OWNER_LABEL, EXTERNAL_LABEL], PAYLOAD, owner_text="跟老张说",
                      v2=True, evidence_ref="msg_1") == Origin.BUTLER_DRAFTED


def test_origin_v2_oc_without_evidence_drafted() -> None:
    """有原话却没有消息 id（拿不出证据）：管家拟的；没原话也没外来：管家拟的。"""
    assert origin_for(OUT, [OWNER_LABEL], PAYLOAD, owner_text="跟老张说", v2=True) \
        == Origin.BUTLER_DRAFTED
    assert origin_for(OUT, [OWNER_LABEL], PAYLOAD, owner_text=None, v2=True,
                      evidence_ref="msg_1") == Origin.BUTLER_DRAFTED


def test_origin_v2_non_oc_unchanged() -> None:
    """第二版下钱、审批与主人地盘的命令照第一版。"""
    for effect in (EffectClass.MONEY, EffectClass.APPROVAL, EffectClass.OWNER_DOMAIN):
        for labels in ([OWNER_LABEL], [EXTERNAL_LABEL]):
            for text in (None, "老张，我晚十分钟到"):
                assert origin_for(effect, labels, PAYLOAD, owner_text=text, v2=True,
                                  evidence_ref="msg_1") \
                    == origin_for(effect, labels, PAYLOAD, owner_text=text)


def test_origin_v1_unchanged() -> None:
    """第一版：OC 有原话也一律管家拟的；外来照旧是外来引出。"""
    assert origin_for(OUT, [OWNER_LABEL], PAYLOAD, owner_text="老张，我晚十分钟到") \
        == Origin.BUTLER_DRAFTED
    assert origin_for(OUT, [OWNER_LABEL], PAYLOAD, owner_text="老张，我晚十分钟到",
                      evidence_ref="msg_1") == Origin.BUTLER_DRAFTED
    assert origin_for(OUT, [EXTERNAL_LABEL], PAYLOAD, owner_text=None) \
        == Origin.EXTERNAL_DERIVED


# ---- ButlerActions ----


class _RecordingBus:
    """只记下 ``dispatch`` 收到的关键字参数。"""

    def __init__(self) -> None:
        """空记录。"""
        self.kwargs: list[dict[str, Any]] = []

    async def dispatch(self, scope: Scope, name: str, payload: Mapping[str, Any],
                       **kwargs: Any) -> CommandResult:
        """记下关键字，办成。"""
        self.kwargs.append(kwargs)
        return CommandResult(ok=True, data={})


def _actions(bus: _RecordingBus, *, v2: bool, effect: EffectClass = OUT) -> ButlerActions:
    """一个只认 ``demo.tell`` 的目录。"""

    class _Spec:
        """够 ``effect_of`` 用的登记项。"""

        def __init__(self) -> None:
            """效应。"""
            self.effect = effect

    specs: dict[str, Any] = {"demo.tell": _Spec()}
    catalog = ToolCatalog(lambda: specs, allow=())
    return ButlerActions(lambda: bus, catalog, v2=v2)  # type: ignore[arg-type,return-value]


async def test_butler_actions_v1_kwargs() -> None:
    """第一版：传给总线的关键字只有 labels、origin、idempotency_key。"""
    bus = _RecordingBus()
    await _actions(bus, v2=False).run(OWNER, "demo.tell", PAYLOAD, labels=[OWNER_LABEL],
                                      owner_text="x", idempotency_key="k",
                                      evidence_ref="msg_1", on_silence="do")
    assert set(bus.kwargs[0]) == {"labels", "origin", "idempotency_key"}
    assert bus.kwargs[0]["origin"] == Origin.BUTLER_DRAFTED


async def test_butler_actions_v2_kwargs() -> None:
    """第二版：另传 evidence_ref、on_silence；来源按第二版定。"""
    bus = _RecordingBus()
    await _actions(bus, v2=True).run(OWNER, "demo.tell", PAYLOAD, labels=[OWNER_LABEL],
                                     owner_text="跟老张说", idempotency_key="k",
                                     evidence_ref="msg_1", on_silence="skip")
    kwargs = bus.kwargs[0]
    assert set(kwargs) == {"labels", "origin", "idempotency_key", "evidence_ref", "on_silence"}
    assert (kwargs["origin"], kwargs["evidence_ref"], kwargs["on_silence"]) == (
        Origin.OWNER_SAID, "msg_1", "skip")
