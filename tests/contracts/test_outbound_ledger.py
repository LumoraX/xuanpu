"""用真目录 ``LedgerOutboundDirectory`` 跑对外渠道的契约套件（N1 验收 #1 前半）。

联系人同时翻译成飞书通讯录里的人（带邮箱）与记忆实体（带别名与主人说过的邮箱）；连接侧发送器是
假的 ``FakeChannels``，只连给定的渠道。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from tests.contracts.outbound_suite import OutboundContract
from tests.fakes.scope import scope_for
from tests.server.outbound.channels import StubPeople, directory_world

if TYPE_CHECKING:
    from collections.abc import Sequence

    from server.contexts.outbound.adapters.directory import LedgerOutboundDirectory
    from server.kernel.connectors.outbound import OutboundChannel, OutboundDirectory
    from tests.contracts.outbound_suite import ContactFixture
    from tests.server.outbound.channels import FakeChannels


class TestLedgerOutbound(OutboundContract):
    """``LedgerOutboundDirectory`` 过对外渠道契约。"""

    def make_directory(self, contacts: Sequence[ContactFixture], *, owner: str,
                       connected: frozenset[OutboundChannel]) -> OutboundDirectory:
        """联系人放进 ``owner`` 的飞书通讯录与记忆，只连 ``connected``。"""
        people = StubPeople(owner)
        world = directory_world(connected=connected, owner=owner, people=people)
        for c in contacts:
            world.contacts.seed(scope_for(owner), name=c.name, emails=(c.address,))
            people.add(c.name, c.aliases, c.address)
        self._channels: dict[int, FakeChannels] = getattr(self, "_channels", {})
        self._channels[id(world.directory)] = world.channels
        return world.directory

    async def reject_next(self, directory: OutboundDirectory, channel: OutboundChannel,
                          code: str, retryable: bool) -> None:
        """让这个渠道的假发送器下一次被拒。"""
        chans = self._channels[id(directory)]
        if channel == "mail":
            chans.mail.fail_next(code, retryable)
        elif channel == "message":
            chans.message.fail_next(code, retryable)
        else:
            chans.invite.fail_next(code, retryable)


def _typed(d: LedgerOutboundDirectory) -> OutboundDirectory:
    """结构上满足 ``OutboundDirectory``（mypy 核对）。"""
    return d
