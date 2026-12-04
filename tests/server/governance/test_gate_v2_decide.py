"""真闸门第二版判定（W3-0 契约稿第 3.3 节）：授权、久不回、R11 同事务记用到、验戳与留痕。

内存存储、固定时钟 ``T``、``FakeBudget``、脚本化的 ``FakeGrants``、``FakeSilence``。
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from server.contexts.governance import events as _events  # noqa: F401 —— 登记事件类型
from server.contexts.governance.adapters.documents import RECORDS
from server.contexts.governance.application.gate_service import GovernedGate
from server.kernel.errors import ConflictError
from server.kernel.gate.policy import R3_REASON, R12_REASON, R13_REASON
from server.kernel.gate.ports import (
    Counterparty,
    EffectClass,
    GateFacts,
    GateRequest,
    GrantMatch,
    Origin,
    SilencePlan,
)
from server.kernel.gate.seal import SealKey
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL, Actor, Label
from server.kernel.storage.memory import MemoryStorage
from tests.fakes.gate import FakeGrants, FakeSilence
from tests.fakes.models import FakeBudget
from tests.fakes.scope import scope_for

T = datetime(2026, 12, 3, 9, 0, tzinfo=UTC)
GRANT = GrantMatch("grt_1", "老周约的会", 1)
PLAN = SilencePlan(wait_until=T + timedelta(hours=24), remind_at=T + timedelta(hours=22))
FACTS = GateFacts(counterparty=(Counterparty("c:zhou", "老周"),), content=("周五可以",),
                  channel="message")
BUTLER = Actor("butler", "butler")
OWNER = scope_for("own_a")
V1_KEYS = {"decision_id", "effect", "action", "target", "verdict", "rule", "summary",
           "tainted", "origin", "change"}


def _req(effect: EffectClass = EffectClass.OUTWARD, *, actor: Actor | None = BUTLER,
         origin: Origin = Origin.BUTLER_DRAFTED, facts: GateFacts | None = FACTS,
         labels: tuple[Label, ...] = (OWNER_LABEL,), **kw: Any) -> GateRequest:
    """造一条请求；缺省是管家拟的、给老周发一条消息。"""
    target = None if effect == EffectClass.OWNER_DOMAIN else "c:zhou"
    return GateRequest(scope=scope_for("own_a", actor), effect=effect, action="test.act",
                       target=target, input_labels=labels, origin=origin,
                       summary="测试动作", change="create", facts=facts, **kw)


def _gate(*, grants: Any = None, silence: Any = None, table: Any = "v2",
          seal_key: SealKey | None = None) -> tuple[GovernedGate, MemoryStorage]:
    """造真闸门与它的内存存储。"""
    storage = MemoryStorage(clock=lambda: T)
    gate = GovernedGate(storage=lambda: storage, budget=FakeBudget, clock=lambda: T,
                        grants=None if grants is None else (lambda: grants),
                        silence=None if silence is None else (lambda: silence),
                        table=table, seal_key=seal_key)
    return gate, storage


async def _payloads(storage: MemoryStorage, type: str) -> list[dict[str, Any]]:
    """读主人 A 某一类事件的载荷。"""
    return [e.payload for e in await storage.read(OWNER, types={type})]


async def _doc(storage: MemoryStorage, decision_id: str) -> dict[str, Any]:
    """读判定文档 body。"""
    found = await storage.documents.get(OWNER, "governance.decision", decision_id)
    assert found is not None
    return dict(found.body)


async def _rows(storage: MemoryStorage) -> list[dict[str, Any]]:
    """读全部留痕行。"""
    return [dict(i.body) for i in (await storage.documents.query(OWNER, RECORDS)).items]


async def test_v1_payload_keys_unchanged() -> None:
    """第一版表：R3 判定的 GateDecided 载荷键与合并前相同。"""
    gate, storage = _gate(table="v1")
    await gate.decide(_req(EffectClass.OWNER_DOMAIN, actor=None, origin=Origin.OWNER_SAID,
                           facts=None))
    (payload,) = await _payloads(storage, "governance.GateDecided")
    assert set(payload) == V1_KEYS


def test_v1_rejects_v2_injections() -> None:
    """第一版表不收钥匙、授权与久不回；不认识的表抛错。"""
    for kw in ({"seal_key": SealKey()}, {"grants": FakeGrants()}, {"silence": FakeSilence()}):
        with pytest.raises(ValueError):
            _gate(table="v1", **kw)
    with pytest.raises(ValueError):
        _gate(table="v3")


async def test_r11_marks_used_same_tx() -> None:
    """R11：放行、依据是授权；GateDecided 之后紧跟 GrantUsed；授权记过用到。"""
    grants = FakeGrants(GRANT, mark_used=True)
    gate, storage = _gate(grants=grants, silence=FakeSilence())
    d = await gate.decide(_req())
    assert (d.verdict, d.basis, d.grant_id) == ("allow", "grant", "grt_1")
    types = [e.type for e in await storage.read(OWNER)]
    assert types == ["governance.GateDecided", "governance.GrantUsed"]
    (used,) = await _payloads(storage, "governance.GrantUsed")
    assert used == {"grant_id": "grt_1", "decision_id": d.decision_id, "action": "test.act",
                    "counterparty_ids": ["c:zhou"]}
    assert grants.used == [d.decision_id]
    (decided,) = await _payloads(storage, "governance.GateDecided")
    assert (decided["basis"], decided["grant_id"]) == ("grant", "grt_1")
    doc = await _doc(storage, d.decision_id)
    assert (doc["basis"], doc["grant_id"], doc["waiting"]) == ("grant", "grt_1", "none")
    assert [r["basis"] for r in await _rows(storage)] == ["grant"]


async def test_mark_used_false_rejudges_r12() -> None:
    """授权落库时不再适用：重判 R12，不给 wait_until，不记 GrantUsed。"""
    silence = FakeSilence(PLAN)
    gate, storage = _gate(grants=FakeGrants(GRANT, mark_used=False), silence=silence)
    d = await gate.decide(_req(on_silence="do"))
    assert (d.verdict, d.wait_until, d.reason, d.basis) == ("confirm", None, R12_REASON, None)
    assert await _payloads(storage, "governance.GrantUsed") == []
    doc = await _doc(storage, d.decision_id)
    assert (doc["grant_id"], doc["wait_until"], doc["waiting"]) == (None, None, "confirm")


async def test_confirm_waiting_and_requested() -> None:
    """管家拟的对外、能等：判定在等，DecisionRequested 带等到几点与草稿号。"""
    facts = replace(FACTS, draft_ref="drf_1")
    gate, storage = _gate(grants=FakeGrants(), silence=FakeSilence(PLAN))
    d = await gate.decide(_req(facts=facts, on_silence="do"))
    assert (d.verdict, d.wait_until) == ("confirm", T + timedelta(hours=24))
    doc = await _doc(storage, d.decision_id)
    assert (doc["waiting"], doc["draft_ref"], doc["on_silence"]) == ("confirm", "drf_1", "do")
    assert datetime.fromisoformat(doc["wait_until"]) == T + timedelta(hours=24)
    (requested,) = await _payloads(storage, "governance.DecisionRequested")
    assert datetime.fromisoformat(requested.pop("wait_until")) == T + timedelta(hours=24)
    assert requested == {"decision_id": d.decision_id, "kind": "confirm",
                         "summary": "测试动作", "action": "test.act", "draft_ref": "drf_1"}


async def test_grant_not_asked_when_money() -> None:
    """钱：不问授权，R13。"""
    grants = FakeGrants(GRANT)
    gate, storage = _gate(grants=grants)
    d = await gate.decide(_req(EffectClass.MONEY))
    assert grants.calls == []
    assert (d.verdict, d.reason) == ("deny", R13_REASON)
    (decided,) = await _payloads(storage, "governance.GateDecided")
    assert decided["rule"] == "R13"
    assert len(await _payloads(storage, "governance.GateDenied")) == 1


async def test_silence_not_asked_when_tainted() -> None:
    """染了外来的管家对外：不问久不回。"""
    silence = FakeSilence(PLAN)
    gate, storage = _gate(silence=silence)
    d = await gate.decide(_req(labels=(OWNER_LABEL, EXTERNAL_LABEL), on_silence="do"))
    assert silence.calls == []
    assert (d.verdict, d.wait_until) == ("confirm", None)
    assert (await _doc(storage, d.decision_id))["tainted"] is True


class _BrokenGrants(FakeGrants):
    """``match`` 抛 ``ConflictError`` 的授权。"""

    async def match(self, request: GateRequest, *, now: datetime) -> GrantMatch | None:
        """一问就抛。"""
        raise ConflictError("授权库忙")


class _BrokenMarkUsed(FakeGrants):
    """``mark_used`` 抛 ``ConflictError`` 的授权。"""

    async def mark_used(self, *args: Any, **kwargs: Any) -> bool:
        """记用到时抛。"""
        raise ConflictError("授权库忙")


@pytest.mark.parametrize("grants", [_BrokenGrants(), _BrokenMarkUsed(GRANT)])
async def test_grant_lookup_error_propagates(grants: FakeGrants) -> None:
    """授权端口的异常照常外抛，存储里没有判定文档、事件与留痕。"""
    gate, storage = _gate(grants=grants)
    with pytest.raises(ConflictError):
        await gate.decide(_req())
    assert (await storage.documents.query(OWNER, "governance.decision")).items == []
    assert await storage.read(OWNER) == []
    assert await _rows(storage) == []


async def test_silence_error_propagates() -> None:
    """久不回端口的异常照常外抛，不落判定文档。"""

    class Broken(FakeSilence):
        """一问就抛。"""

        async def plan(self, request: GateRequest, *, now: datetime) -> SilencePlan | None:
            """抛。"""
            raise TimeoutError("久不回规划超时")

    gate, storage = _gate(silence=Broken())
    with pytest.raises(TimeoutError):
        await gate.decide(_req(on_silence="do"))
    assert (await storage.documents.query(OWNER, "governance.decision")).items == []


async def test_claimed_origin_recorded() -> None:
    """调用方带来的 claimed_origin 原样进事件与判定文档。"""
    gate, storage = _gate()
    d = await gate.decide(_req(claimed_origin=Origin.OWNER_SAID))
    (decided,) = await _payloads(storage, "governance.GateDecided")
    assert decided["claimed_origin"] == "owner_said"
    assert (await _doc(storage, d.decision_id))["claimed_origin"] == "owner_said"


def _dump(value: object) -> str:
    """序列化成一段文本，找戳用。"""
    return json.dumps(value, ensure_ascii=False, default=str)


async def test_direct_owner_said_demoted_by_gate() -> None:
    """不经总线直接声称主人说的：闸门自己降级；同一请求盖了戳才放行；戳不落任何地方。"""
    key = SealKey()
    gate, storage = _gate(seal_key=key)
    unsealed = _req(origin=Origin.OWNER_SAID, evidence_ref="msg_1")
    d = await gate.decide(unsealed)
    assert d.verdict == "confirm"
    doc = await _doc(storage, d.decision_id)
    (decided,) = await _payloads(storage, "governance.GateDecided")
    for body in (doc, decided):
        assert (body["origin"], body["claimed_origin"]) == ("butler_drafted", "owner_said")
    assert [r["origin"] for r in await _rows(storage)] == ["butler_drafted"]
    assert doc["evidence_ref"] == "msg_1"

    seal = key.seal(unsealed)
    ok = await gate.decide(replace(unsealed, owner_seal=seal))
    assert (ok.verdict, ok.basis) == ("allow", "owner_said")
    ok_doc = await _doc(storage, ok.decision_id)
    assert (ok_doc["origin"], ok_doc["claimed_origin"], ok_doc["basis"]) == (
        "owner_said", None, "owner_said")
    mac = seal.mac.hex()
    docs = (await storage.documents.query(OWNER, "governance.decision")).items
    assert mac not in _dump([dict(i.body) for i in docs])
    assert mac not in _dump([e.payload for e in await storage.read(OWNER)])
    assert mac not in _dump(await _rows(storage))
    assert seal.mac.decode("latin-1") not in _dump(await _rows(storage))


async def test_v2_owner_domain_reason_same() -> None:
    """第二版表下主人地盘的判定：理由同第一版，GateDecided 没有新键。"""
    gate, storage = _gate(grants=FakeGrants(), silence=FakeSilence(PLAN))
    d = await gate.decide(_req(EffectClass.OWNER_DOMAIN, facts=None))
    assert (d.verdict, d.reason) == ("allow", R3_REASON)
    (decided,) = await _payloads(storage, "governance.GateDecided")
    assert set(decided) == V1_KEYS
    assert [r["basis"] for r in await _rows(storage)] == [None]


async def test_carried_labels_recorded_tainted() -> None:
    """被发送的东西自带外来标签：判定文档与事件记 tainted。"""
    gate, storage = _gate()
    facts = replace(FACTS, carried_labels=(EXTERNAL_LABEL,))
    d = await gate.decide(_req(facts=facts))
    assert d.verdict == "confirm"
    (decided,) = await _payloads(storage, "governance.GateDecided")
    assert decided["tainted"] is True
    assert (await _doc(storage, d.decision_id))["tainted"] is True
