"""用假实现跑互联的契约套件（W4-0 契约稿第 5 节），外加线上格式、事件载荷与假实现自身的行为。"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from pydantic import ValidationError

from server.composition import import_event_modules
from server.kernel.errors import ConflictError, InvalidRequestError
from server.kernel.events.registry import registered
from server.kernel.federation import wire
from server.kernel.federation.ports import BindingId, FederationEnvelope, PeerNode
from server.kernel.scope import OwnerId
from tests.contracts.federation_suite import (
    ORG,
    FederationContract,
    FederationHarness,
)
from tests.fakes.federation import FakeFederationNetwork
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

T0 = datetime(2026, 12, 7, 9, tzinfo=UTC)


def _network(clock: Callable[[], datetime], persons: Mapping[str, str],
             organizations: Mapping[str, str]) -> FakeFederationNetwork:
    """按「主人 id → 显示名」登记个人与组织。"""
    net = FakeFederationNetwork(clock)
    for owner, name in persons.items():
        net.add_owner(owner, "person", name)
    for owner, name in organizations.items():
        net.add_owner(owner, "organization", name)
    return net


class TestFakeFederation(FederationContract):
    """``FakeFederationNetwork`` 过互联契约。"""

    def make_federation(self, clock: Callable[[], datetime], *, persons: Mapping[str, str],
                        organizations: Mapping[str, str]) -> FederationHarness:
        """同一个假网络同时当四个端口。"""
        net = _network(clock, persons, organizations)
        return FederationHarness(identity=net, outbox=net, inbox=net, registry=net,
                                 received=net.received)


def _fresh() -> FakeFederationNetwork:
    """个人甲、组织 o 的假网络，钟停在 ``T0``。"""
    return _network(lambda: T0, {"own_a": "甲"}, {"own_o": "某组织"})


async def test_every_delivery_goes_through_json() -> None:
    """主人之间每一封信都留下 JSON 原文，且只含引用与载荷，没有私钥。"""
    net = _fresh()
    invite = await net.issue_invite(ORG)
    binding = await net.accept_invite(scope_for("own_a"), invite)
    await net.send(scope_for("own_a"), binding.binding_id, topic="receipt.ack",
                   payload={"ref": "fenv_x"}, idempotency_key="k")
    await net.leave(scope_for("own_a"), binding.binding_id)
    topics = [json.loads(text)["topic"] for text in net.wire_log]
    assert topics == ["invite.accept", "receipt.ack", "member.leave"]
    assert all("private" not in text for text in net.wire_log)


async def test_fake_records_lifecycle_events() -> None:
    """身份、邀请、加入、发信、收信、退出各记一条事件，载荷都过登记的模型。"""
    import_event_modules()
    net = _fresh()
    invite = await net.issue_invite(ORG)
    binding = await net.accept_invite(scope_for("own_a"), invite)
    await net.leave(scope_for("own_a"), binding.binding_id)
    org_events = [n for n, _ in net._node("own_o").events]
    assert org_events == ["federation.IdentityCreated", "federation.InviteIssued",
                          "federation.MemberJoined", "federation.EnvelopeReceived",
                          "federation.MemberLeft", "federation.EnvelopeReceived"]
    member_events = [n for n, _ in net._node("own_a").events]
    assert member_events == ["federation.IdentityCreated", "federation.EnvelopeSent",
                             "federation.MemberJoined", "federation.EnvelopeSent",
                             "federation.MemberLeft"]
    for owner in ("own_o", "own_a"):
        for name, payload in net._node(owner).events:
            registered(name).model_validate(payload)


async def test_accept_twice_conflicts_and_org_cannot_accept() -> None:
    """已是成员再接同一家的邀请冲突；组织不能接受邀请。"""
    net = _network(lambda: T0, {"own_a": "甲"}, {"own_o": "某组织", "own_p": "另一家"})
    await net.accept_invite(scope_for("own_a"), await net.issue_invite(ORG))
    with pytest.raises(ConflictError):
        await net.accept_invite(scope_for("own_a"), await net.issue_invite(ORG))
    with pytest.raises(InvalidRequestError):
        await net.accept_invite(scope_for("own_p"), await net.issue_invite(ORG))


def test_wire_roundtrip_and_signing_bytes() -> None:
    """线上格式往返不变；签名字节不含签名本身、键有序；公钥与 peer id 的形状。"""
    key = wire.generate_private_key()
    public = wire.public_key_of(key)
    assert public.startswith("ed25519:") and len(public) == len("ed25519:") + 43
    peer_id = wire.peer_id_for(public)
    assert peer_id.startswith("peer_") and len(peer_id) == len("peer_") + 26
    peer = PeerNode(OwnerId("own_a"), "person", "甲", public, "loopback://own_a")
    env = FederationEnvelope("fenv_1", BindingId("bnd_1"), public, public, "receipt.ack",
                             {"b": 1, "a": "中"}, T0, "00" * 16, "sig")
    assert wire.envelope_from_wire(json.loads(json.dumps(wire.envelope_to_wire(env)))) == env
    assert wire.peer_from_wire(wire.peer_to_wire(peer)) == peer
    signing = wire.envelope_signing_bytes(env)
    assert b"signature" not in signing and "中".encode() in signing
    assert signing == wire.canonical_json(json.loads(signing))
    sig = wire.sign_bytes(key, signing)
    assert wire.verify_signature(public, signing, sig)
    assert not wire.verify_signature(public, signing + b" ", sig)


@pytest.mark.parametrize("bad", [
    {"topic": "nope"}, {"payload": []}, {"sent_at": "2026-12-07T09:00:00"},
])
def test_wire_rejects_bad_envelopes(bad: dict[str, Any]) -> None:
    """不认得的主题、不是对象的载荷、不带时区的时间都抛 ``ValueError``。"""
    env = FederationEnvelope("fenv_1", BindingId("bnd_1"), "k", "k", "receipt.ack", {}, T0,
                             "00", "s")
    with pytest.raises(ValueError, match=r"."):
        wire.envelope_from_wire({**wire.envelope_to_wire(env), **bad})


FEDERATION_SAMPLES: list[tuple[str, dict[str, Any]]] = [
    ("federation.IdentityCreated", {"owner_id": "own_a", "public_key": "ed25519:x"}),
    ("federation.InviteIssued", {"invite_id": "inv_1", "org_owner_id": "own_o",
                                 "expires_at": (T0 + timedelta(hours=72)).isoformat()}),
    ("federation.MemberJoined", {"binding_id": "bnd_1", "org_owner_id": "own_o",
                                 "member_owner_id": "own_a"}),
    ("federation.MemberLeft", {"binding_id": "bnd_1", "org_owner_id": "own_o",
                               "member_owner_id": "own_a"}),
    ("federation.EnvelopeSent", {"envelope_id": "fenv_1", "binding_id": "bnd_1",
                                 "topic": "assignment.update", "summary": "发出交办进展"}),
    ("federation.EnvelopeReceived", {"envelope_id": "fenv_1", "binding_id": "bnd_1",
                                     "topic": "assignment.dispatch", "sender_owner_id": "own_o",
                                     "summary": "收到组织的交办"}),
]
"""六个互联事件各一条合法载荷。"""


@pytest.mark.parametrize(("name", "payload"), FEDERATION_SAMPLES)
def test_federation_event_payloads(name: str, payload: dict[str, Any]) -> None:
    """合法载荷能过；多一个键被拒。"""
    import_event_modules()
    model = registered(name)
    model.model_validate(payload)
    with pytest.raises(ValidationError):
        model.model_validate({**payload, "extra": 1})


def test_envelope_summary_max_200_and_topic_checked() -> None:
    """摘要最多 200 字；主题只收契约稿列出的取值。"""
    import_event_modules()
    model = registered("federation.EnvelopeReceived")
    ok = {**FEDERATION_SAMPLES[5][1], "summary": "收" * 200}
    model.model_validate(ok)
    with pytest.raises(ValidationError):
        model.model_validate({**ok, "summary": "收" * 201})
    with pytest.raises(ValidationError):
        model.model_validate({**ok, "topic": "chat"})
