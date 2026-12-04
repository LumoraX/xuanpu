"""对外渠道的契约套件（契约稿第 7 节）：假实现在 W3-0 跑，N1 的真实现继承同一个类再跑一遍。

用法：继承 ``OutboundContract``，实现两个钩子：

- ``make_directory(contacts, *, owner, connected)``：只给主人 ``owner`` 放这些联系人、只连 ``connected``
  这几种渠道，交回一个 ``OutboundDirectory``（N1 把 ``ContactFixture`` 翻译成通讯录来源与记忆实体）；
- ``reject_next(directory, channel, code, retryable)``：让这个渠道的下一次发送被对方平台明确拒绝。

本模块不以 ``test_`` 开头、基类不以 ``Test`` 开头，pytest 不会单独收集它。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, get_args

import pytest

from server.kernel.connectors.outbound import (
    ChannelNotConnected,
    OutboundChannel,
    OutboundMail,
    Recipient,
    SendRejected,
)
from server.kernel.scope import OWNER_LABEL
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from collections.abc import Sequence

    from server.kernel.connectors.outbound import OutboundDirectory

A = scope_for("own_a")
B = scope_for("own_b")
ALL: frozenset[OutboundChannel] = frozenset(get_args(OutboundChannel))


@dataclass(frozen=True)
class ContactFixture:
    """测试里的一位联系人（与 ``tests.fakes.outbound.FakeContact`` 同形，契约稿第 11.2 节）。"""

    name: str
    aliases: tuple[str, ...] = ()
    channels: tuple[OutboundChannel, ...] = ("mail", "message", "invite")
    address: str = ""


def mail_to(*recipients: Recipient, subject: str = "周五的会") -> OutboundMail:
    """造一封发给这些人的邮件（主人自己的内容）。"""
    return OutboundMail(to=recipients, subject=subject, body="老张，周五的会改到下午三点。",
                        signature="小李", label=OWNER_LABEL)


class OutboundContract:
    """``OutboundDirectory`` 与各发送器的契约：认人、隔离、幂等、没连、被拒、地址不外露。"""

    def make_directory(self, contacts: Sequence[ContactFixture], *, owner: str,
                       connected: frozenset[OutboundChannel]) -> OutboundDirectory:
        """钩子：给主人 ``owner`` 放这些联系人、只连 ``connected`` 这几种渠道。"""
        raise NotImplementedError

    async def reject_next(self, directory: OutboundDirectory, channel: OutboundChannel,
                          code: str, retryable: bool) -> None:
        """钩子：让 ``channel`` 的下一次发送被对方平台拒绝（``SendRejected``）。"""
        raise NotImplementedError

    def _zhang(self, connected: frozenset[OutboundChannel] = ALL) -> OutboundDirectory:
        """只给 A 放一位「老张」（别名「张伟」）。"""
        return self.make_directory(
            [ContactFixture("老张", aliases=("张伟",), address="zhang@example.com")],
            owner="own_a", connected=connected)

    async def _one(self, d: OutboundDirectory, name: str = "老张") -> Recipient:
        """按称呼认出唯一的一个收件人。"""
        found = await d.resolve(A, name, channel="mail")
        assert len(found) == 1
        return found[0]

    async def test_resolve_exact_name_and_alias_only(self) -> None:
        """名字或别名归一后全等才算候选；不做模糊匹配。"""
        d = self._zhang()
        assert [r.name for r in await d.resolve(A, "老张", channel="mail")] == ["老张"]
        assert len(await d.resolve(A, " 张伟 ", channel=None)) == 1
        assert await d.resolve(A, "张", channel="mail") == []
        assert await d.resolve(A, "老张的同事", channel="mail") == []

    async def test_two_same_names_are_two_candidates(self) -> None:
        """两个「老张」是两个候选，``contact_id`` 不同。"""
        d = self.make_directory([ContactFixture("老张", address="z1@example.com"),
                                 ContactFixture("老张", address="z2@example.com")],
                                owner="own_a", connected=ALL)
        found = await d.resolve(A, "老张", channel="mail")
        assert len(found) == 2
        assert found[0].contact_id != found[1].contact_id

    async def test_resolve_isolated_between_owners(self) -> None:
        """B 查不到 A 的联系人，按 A 的 ``contact_id`` 也取不到。"""
        d = self._zhang()
        zhang = await self._one(d)
        assert await d.resolve(B, "老张", channel="mail") == []
        assert await d.resolve(B, "老张", channel=None) == []
        assert await d.get(B, zhang.contact_id, channel="mail") is None

    async def test_get_unknown_none(self) -> None:
        """不认识的 ``contact_id`` 交回 ``None``；认识的按 id 取回同一个人。"""
        d = self._zhang()
        assert await d.get(A, "fake.contact:999", channel="mail") is None
        zhang = await self._one(d)
        assert await d.get(A, zhang.contact_id, channel="mail") == zhang

    async def test_same_idempotency_key_sends_once(self) -> None:
        """同一 ``idempotency_key`` 发两次，第二次交回第一次的回执。"""
        d = self._zhang()
        mail = mail_to(await self._one(d))
        r1 = await (await d.mail(A)).send(A, mail, idempotency_key="k1")
        r2 = await (await d.mail(A)).send(A, mail, idempotency_key="k1")
        assert r1 == r2
        r3 = await (await d.mail(A)).send(A, mail, idempotency_key="k1b")
        assert r3.external_id != r1.external_id

    async def test_channel_not_connected(self) -> None:
        """没连的渠道取发送器抛 ``ChannelNotConnected``，带上是哪个渠道。"""
        d = self._zhang(connected=frozenset({"mail"}))
        await d.mail(A)
        with pytest.raises(ChannelNotConnected) as e:
            await d.messages(A)
        assert e.value.channel == "message"
        with pytest.raises(ChannelNotConnected) as e2:
            await d.invites(A)
        assert e2.value.channel == "invite"

    async def test_send_rejected_retryable_flag(self) -> None:
        """对方明确拒了：``reject_code``、``retryable`` 原样带出，``code`` 仍是错误信封的。"""
        d = self._zhang()
        mail = mail_to(await self._one(d))
        await self.reject_next(d, "mail", "quota_exceeded", True)
        with pytest.raises(SendRejected) as e:
            await (await d.mail(A)).send(A, mail, idempotency_key="k2")
        assert (e.value.reject_code, e.value.retryable) == ("quota_exceeded", True)
        assert e.value.code == "send_rejected"

    async def test_address_never_in_receipt_ref(self) -> None:
        """收件地址不出现在回执的 ``ref`` 与 ``external_id`` 里。"""
        d = self._zhang()
        zhang = await self._one(d)
        assert zhang.address == "zhang@example.com"
        r = await (await d.mail(A)).send(A, mail_to(zhang), idempotency_key="k3")
        assert "zhang@example.com" not in r.ref
        assert "zhang@example.com" not in r.external_id
