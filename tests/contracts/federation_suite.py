"""互联的契约套件（W4-0 契约稿第 5、11 节）：假实现在 W4-0 跑，O1 的真实现继承同一个类再跑一遍。

用法：继承 ``FederationContract``，实现一个钩子：

- ``make_federation(clock, *, persons, organizations)``：交回 ``FederationHarness``。``persons`` 与
  ``organizations`` 是「主人 id → 显示名」，钩子负责把它们建成活跃的个人与组织主人；``clock`` 是
  可拨的钟，邀请有效期与重放时间窗都按它算。``received(scope)`` 交回该主人事件日志里全部
  ``federation.EnvelopeReceived`` 的载荷（按发生先后）。

布置：个人 ``own_a``（甲）、``own_b``（乙），组织 ``own_o``（某组织，``own_a`` 是管理员）。时钟起点
``2026-12-07T09:00Z``，重放时间窗按配置缺省 300 秒。本模块不以 ``test_`` 开头、基类不以 ``Test``
开头，pytest 不会单独收集它。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from ulid import ULID

from server.kernel.errors import InvalidRequestError
from server.kernel.federation.ports import (
    BindingId,
    BindingInactive,
    FederationEnvelope,
    FederationSignatureInvalid,
    InviteExpired,
    ReplayDetected,
)
from server.kernel.federation.wire import envelope_signing_bytes
from server.kernel.scope import Actor, OwnerId
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Mapping

    from server.kernel.federation.ports import (
        FederationIdentity,
        FederationInbox,
        FederationOutbox,
        FederationTopic,
        MembershipBinding,
        MembershipRegistry,
    )
    from server.kernel.scope import Scope

T0 = datetime(2026, 12, 7, 9, tzinfo=UTC)
A = scope_for("own_a")
B = scope_for("own_b")
ORG = scope_for("own_o", Actor("owner", "own_a"))
"""组织管理员作用域：组织 ``own_o`` 的私人隔间，执行者是管理员 ``own_a``。"""
PERSONS = {"own_a": "甲", "own_b": "乙"}
ORGANIZATIONS = {"own_o": "某组织"}


@dataclass(frozen=True)
class FederationHarness:
    """被测的一套互联实现：四个端口与读事件日志的钩子。"""

    identity: FederationIdentity
    outbox: FederationOutbox
    inbox: FederationInbox
    registry: MembershipRegistry
    received: Callable[[Scope], Awaitable[list[dict[str, Any]]]]


class _Clock:
    """可拨的钟。"""

    def __init__(self) -> None:
        """从 ``T0`` 起。"""
        self.now = T0

    def __call__(self) -> datetime:
        """当前时间。"""
        return self.now


class FederationContract:
    """``FederationIdentity`` / ``Outbox`` / ``Inbox`` / ``MembershipRegistry`` 的契约。"""

    def make_federation(self, clock: Callable[[], datetime], *, persons: Mapping[str, str],
                        organizations: Mapping[str, str]) -> FederationHarness:
        """造一套互联实现（见模块说明）。"""
        raise NotImplementedError

    def _setup(self) -> tuple[FederationHarness, _Clock]:
        """标准布置。"""
        clock = _Clock()
        return self.make_federation(clock, persons=PERSONS, organizations=ORGANIZATIONS), clock

    async def _joined(self, fed: FederationHarness) -> MembershipBinding:
        """组织签邀请、甲接受，交回甲这边的绑定。"""
        invite = await fed.registry.issue_invite(ORG)
        return await fed.registry.accept_invite(A, invite)

    async def _envelope(self, fed: FederationHarness, binding: MembershipBinding, *,
                        topic: FederationTopic = "assignment.update",
                        sent_at: datetime = T0, nonce: str | None = None) -> FederationEnvelope:
        """以成员身份手工装一封给组织的信并签名（不经发件箱）。"""
        unsigned = FederationEnvelope(
            envelope_id=f"fenv_{ULID()}", binding_id=binding.binding_id,
            sender_key=binding.member_peer.public_key, recipient_key=binding.org_peer.public_key,
            topic=topic, payload={"assignment_id": "asg_1", "state": "accepted"},
            sent_at=sent_at, nonce=nonce or ULID().hex, signature="")
        member = scope_for(str(binding.member_owner_id))
        signature = await fed.identity.sign(member, envelope_signing_bytes(unsigned))
        return replace(unsigned, signature=signature)

    async def test_identity_is_stable_and_signs(self) -> None:
        """身份幂等；签名验得过，改 1 字节数据、改签名、换别人的公钥都验不过。"""
        fed, _ = self._setup()
        peer = await fed.identity.ensure_identity(A)
        assert peer.public_key.startswith("ed25519:")
        assert (peer.owner_id, peer.kind, peer.display_name) == ("own_a", "person", "甲")
        assert await fed.identity.ensure_identity(A) == peer
        other = await fed.identity.ensure_identity(B)
        assert other.public_key != peer.public_key
        data = b'{"hello":"world"}'
        sig = await fed.identity.sign(A, data)
        assert fed.identity.verify(peer.public_key, data, sig) is True
        assert fed.identity.verify(peer.public_key, b'{"hello":"worle"}', sig) is False
        flipped = ("B" if sig[0] == "A" else "A") + sig[1:]
        assert fed.identity.verify(peer.public_key, data, flipped) is False
        assert fed.identity.verify(other.public_key, data, sig) is False
        assert fed.identity.verify("ed25519:不是钥匙", data, sig) is False

    async def test_handshake_builds_binding_on_both_sides(self) -> None:
        """接受邀请后两边各有一份同号绑定；组织收到 ``invite.accept``。"""
        fed, _ = self._setup()
        mine = await self._joined(fed)
        assert (mine.org_owner_id, mine.member_owner_id, mine.role, mine.state) == (
            "own_o", "own_a", "member", "active")
        assert mine.org_peer.kind == "organization"
        theirs = await fed.registry.get_binding(ORG, mine.binding_id)
        assert theirs is not None
        assert (theirs.member_owner_id, theirs.role, theirs.state) == ("own_a", "member", "active")
        assert theirs.member_peer.public_key == mine.member_peer.public_key
        topics = [e["topic"] for e in await fed.received(ORG)]
        assert topics == ["invite.accept"]

    async def test_admin_binding_reaches_admin(self) -> None:
        """建管理员绑定：组织这边 ``role="admin"``，管理员自己名下也有同号一份。"""
        fed, _ = self._setup()
        binding = await fed.registry.create_admin_binding(ORG, admin_owner_id=OwnerId("own_a"))
        assert (binding.role, binding.member_owner_id, binding.state) == ("admin", "own_a", "active")
        mine = await fed.registry.get_binding(A, binding.binding_id)
        assert mine is not None and mine.role == "admin"

    async def test_send_delivers_once_per_idempotency_key(self) -> None:
        """成员发信：组织收到一条 ``EnvelopeReceived``；同一幂等键再发交回同号、不重投。"""
        fed, _ = self._setup()
        mine = await self._joined(fed)
        payload = {"assignment_id": "asg_1", "state": "accepted"}
        first = await fed.outbox.send(A, mine.binding_id, topic="assignment.update",
                                      payload=payload, idempotency_key="k1")
        again = await fed.outbox.send(A, mine.binding_id, topic="assignment.update",
                                      payload=payload, idempotency_key="k1")
        assert first == again and first.startswith("fenv_")
        got = [e for e in await fed.received(ORG) if e["topic"] == "assignment.update"]
        assert len(got) == 1
        assert (got[0]["envelope_id"], got[0]["binding_id"], got[0]["sender_owner_id"]) == (
            first, mine.binding_id, "own_a")
        assert len(got[0]["summary"]) <= 200

    async def test_tampered_envelope_rejected(self) -> None:
        """改了载荷或签名的信被拒（401），收件主人的日志里没有它。"""
        fed, _ = self._setup()
        mine = await self._joined(fed)
        good = await self._envelope(fed, mine)
        with pytest.raises(FederationSignatureInvalid) as caught:
            await fed.inbox.receive(replace(good, payload={**good.payload, "state": "declined"}))
        assert caught.value.status == 401
        sig = good.signature
        with pytest.raises(FederationSignatureInvalid):
            await fed.inbox.receive(replace(good, signature=("B" if sig[0] == "A" else "A") + sig[1:]))
        assert good.envelope_id not in [e["envelope_id"] for e in await fed.received(ORG)]
        assert await fed.inbox.receive(good) == good.envelope_id

    async def test_replay_and_stale_rejected(self) -> None:
        """同一封重投只收一次；换了号却用旧 ``nonce``、或时间超出前后 5 分钟都被拒。"""
        fed, clock = self._setup()
        mine = await self._joined(fed)
        good = await self._envelope(fed, mine, nonce="aa" * 16)
        assert await fed.inbox.receive(good) == good.envelope_id
        assert await fed.inbox.receive(good) == good.envelope_id
        assert [e["envelope_id"] for e in await fed.received(ORG)].count(good.envelope_id) == 1
        with pytest.raises(ReplayDetected):
            await fed.inbox.receive(await self._envelope(fed, mine, nonce="aa" * 16))
        clock.now = T0 + timedelta(minutes=6)
        with pytest.raises(ReplayDetected):
            await fed.inbox.receive(await self._envelope(fed, mine, sent_at=T0))
        with pytest.raises(ReplayDetected):
            await fed.inbox.receive(await self._envelope(fed, mine,
                                                         sent_at=T0 + timedelta(minutes=12)))
        fresh = await self._envelope(fed, mine, sent_at=clock.now - timedelta(minutes=4))
        assert await fed.inbox.receive(fresh) == fresh.envelope_id

    async def test_invite_expired_or_forged_rejected(self) -> None:
        """过期的邀请拒收；改过的邀请验签不过；都不留下绑定。"""
        fed, clock = self._setup()
        invite = await fed.registry.issue_invite(ORG, ttl_hours=1)
        assert invite.expires_at == invite.issued_at + timedelta(hours=1)
        with pytest.raises(FederationSignatureInvalid):
            await fed.registry.accept_invite(A, replace(invite, expires_at=T0 + timedelta(days=9)))
        clock.now = T0 + timedelta(hours=2)
        with pytest.raises(InviteExpired):
            await fed.registry.accept_invite(A, invite)
        assert await fed.registry.list_bindings(A, state="all") == []
        assert await fed.registry.list_bindings(ORG, state="all") == []

    async def test_leave_blocks_further_mail(self) -> None:
        """退出后两边都是 ``exited``；任一方再用这条绑定发信、手工投信都被拒。"""
        fed, clock = self._setup()
        mine = await self._joined(fed)
        clock.now = T0 + timedelta(minutes=1)
        left = await fed.registry.leave(A, mine.binding_id, reason="换工作")
        assert (left.state, left.exited_at) == ("exited", clock.now)
        theirs = await fed.registry.get_binding(ORG, mine.binding_id)
        assert theirs is not None and theirs.state == "exited"
        with pytest.raises(BindingInactive):
            await fed.outbox.send(A, mine.binding_id, topic="assignment.update",
                                  payload={}, idempotency_key="after")
        with pytest.raises(BindingInactive):
            await fed.outbox.send(ORG, mine.binding_id, topic="assignment.dispatch",
                                  payload={}, idempotency_key="after")
        with pytest.raises(BindingInactive):
            await fed.inbox.receive(await self._envelope(fed, mine, sent_at=clock.now))
        assert await fed.registry.list_bindings(A) == []
        assert [b.binding_id for b in await fed.registry.list_bindings(A, state="exited")] == [
            mine.binding_id]

    async def test_owners_see_only_their_own(self) -> None:
        """乙看不到甲的绑定与收信；个人主人不能签邀请；绑定号不存在发信被拒。"""
        fed, _ = self._setup()
        mine = await self._joined(fed)
        assert await fed.registry.get_binding(B, mine.binding_id) is None
        assert await fed.registry.list_bindings(B, state="all") == []
        assert await fed.received(B) == []
        assert [b.binding_id for b in await fed.registry.list_bindings(ORG)] == [mine.binding_id]
        with pytest.raises(InvalidRequestError):
            await fed.registry.issue_invite(A)
        with pytest.raises(BindingInactive):
            await fed.outbox.send(B, mine.binding_id, topic="assignment.update",
                                  payload={}, idempotency_key="b")
        with pytest.raises(BindingInactive):
            await fed.outbox.send(A, BindingId("bnd_nope"), topic="assignment.update",
                                  payload={}, idempotency_key="nope")
