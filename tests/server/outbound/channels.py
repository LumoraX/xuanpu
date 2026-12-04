"""测试用的连接侧发送器与真目录的拼装：``FakeChannels`` 按结构实现 ``ChannelSenders``。

``directory_world(...)`` 造一套：内存存储、假来源目录（假通讯录挂在 ``feishu.contact``）、假记忆、
假发送器与 ``LedgerOutboundDirectory``；把联系人同时放进通讯录与记忆实体（契约稿第 7 节的翻译）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from server.contexts.memory.api import Assertion, AssertionDraft, Entity
from server.contexts.outbound.adapters.directory import LedgerOutboundDirectory
from server.kernel.scope import OWNER_LABEL
from server.kernel.storage.memory import MemoryStorage
from tests.fakes.memory import FakeMemory
from tests.fakes.outbound import (
    FakeInviteResponder,
    FakeInviteSender,
    FakeMailSender,
    FakeMessageSender,
)
from tests.fakes.scheduler import FakeClock
from tests.fakes.scope import scope_for
from tests.fakes.sources import FakeContacts, FakeSourceDirectory

if TYPE_CHECKING:
    from server.kernel.connectors.outbound import OutboundChannel
    from server.kernel.scope import Scope

T0 = datetime(2026, 12, 4, 9, 0, tzinfo=UTC)


@dataclass
class FakeChannels:
    """假的连接侧发送器：只连 ``connected`` 里的渠道；各渠道一个假发送器。"""

    connected: frozenset[OutboundChannel] = frozenset({"mail", "message", "invite"})
    owner_id: str = "own_a"
    mail: FakeMailSender = field(default_factory=lambda: FakeMailSender("feishu.mail_send"))
    message: FakeMessageSender = field(
        default_factory=lambda: FakeMessageSender("feishu.message_send"))
    invite: FakeInviteSender = field(
        default_factory=lambda: FakeInviteSender("feishu.calendar_invite"))
    responder: FakeInviteResponder = field(
        default_factory=lambda: FakeInviteResponder("feishu.calendar_invite"))
    calls: list[tuple[str, str | None]] = field(default_factory=list)

    def _on(self, scope: Scope, channel: OutboundChannel) -> bool:
        """这位主人连了这个渠道没有。"""
        return scope.owner_id == self.owner_id and channel in self.connected

    async def mail_sender(self, scope: Scope, *, source_id: str | None) -> Any:
        """发信器。"""
        self.calls.append(("mail", source_id))
        return self.mail if self._on(scope, "mail") else None

    async def message_sender(self, scope: Scope) -> Any:
        """发消息器。"""
        self.calls.append(("message", None))
        return self.message if self._on(scope, "message") else None

    async def invite_sender(self, scope: Scope, *, source_id: str) -> Any:
        """发邀请器。"""
        self.calls.append(("invite", source_id))
        return self.invite if self._on(scope, "invite") else None

    async def invite_responder(self, scope: Scope, *, source_id: str) -> Any:
        """回邀请器。"""
        self.calls.append(("respond", source_id))
        return self.responder if self._on(scope, "invite") else None


@dataclass
class StubPeople:
    """同步可摆的记忆（只实现目录用到的三个读法），契约套件的同步钩子里用。"""

    owner_id: str
    people: list[tuple[Entity, str]] = field(default_factory=list)

    def add(self, name: str, aliases: tuple[str, ...], email: str) -> None:
        """放一个人与主人说过的邮箱。"""
        self.people.append((Entity(f"ent_{len(self.people) + 1}", "person", name, aliases,
                                   OWNER_LABEL), email))

    async def entities(self, scope: Scope, *, kind: str | None = None, q: str | None = None,
                       limit: int = 20) -> list[Entity]:
        """名字或别名含 ``q`` 的人。"""
        if scope.owner_id != self.owner_id:
            return []
        return [e for e, _ in self.people
                if q is None or q in e.name or any(q in a for a in e.aliases)][:limit]

    async def entity(self, scope: Scope, entity_id: str) -> Entity | None:
        """按号取。"""
        if scope.owner_id != self.owner_id:
            return None
        return next((e for e, _ in self.people if e.id == entity_id), None)

    async def find(self, scope: Scope, *, subject: Any = None, text: str | None = None,
                   limit: int = 20, include_inactive: bool = False) -> list[Assertion]:
        """这个人的邮箱断言（主人说的）。"""
        if scope.owner_id != self.owner_id:
            return []
        return [Assertion(subject=e.id, predicate="contact.email", value=email,
                          provenance="owner_said", source_kind="conversation", source_ref=None,
                          label=OWNER_LABEL, id=f"asr_{e.id}", recorded_at=T0, state="active",
                          revision_id=f"rev_{e.id}")
                for e, email in self.people
                if (subject is None or subject == e.id) and (text is None or text in email)]


@dataclass
class DirectoryWorld:
    """一套接好的真目录。"""

    clock: FakeClock
    storage: MemoryStorage
    sources: FakeSourceDirectory
    contacts: FakeContacts
    memory: FakeMemory
    channels: FakeChannels
    directory: LedgerOutboundDirectory
    entity_ids: int = 0

    async def person(self, owner: str, name: str, *, aliases: tuple[str, ...] = (),
                     email: str | None = None, provenance: str = "owner_said") -> str:
        """在记忆里放一个人（可带邮箱断言），交回实体号。"""
        self.entity_ids += 1
        scope = scope_for(owner)
        entity_id = f"ent_{self.entity_ids}"
        await self.memory.add_entity(scope, Entity(entity_id, "person", name, aliases,
                                                   OWNER_LABEL))
        if email is not None:
            await self.memory.record(scope, AssertionDraft(
                subject=entity_id, predicate="contact.email", value=email,
                provenance=provenance, source_kind="conversation",  # type: ignore[arg-type]
                source_ref=None, label=OWNER_LABEL))
        return entity_id


def directory_world(*, connected: frozenset[OutboundChannel] | None = None,
                    owner: str = "own_a", primary_calendar: str | None = "feishu.calendar",
                    channels: FakeChannels | None = None, people: Any = None) -> DirectoryWorld:
    """造一套真目录：假通讯录（``feishu.contact``）只连给 ``owner``，主日历是 ``primary_calendar``；

    给了 ``people`` 就用它当记忆（契约套件的同步钩子用 ``StubPeople``）。
    """
    clock = FakeClock(T0)
    storage = MemoryStorage(clock=lambda: clock.now)
    sources = FakeSourceDirectory()
    contacts = FakeContacts(source_id="feishu.contact")
    sources.connect(owner, "contact", contacts, primary=True)
    if primary_calendar is not None:
        sources._primary[(owner, "calendar")] = primary_calendar  # noqa: SLF001 —— 只要「以谁为准」
    memory = FakeMemory(storage, clock=lambda: clock.now)
    chans = channels or FakeChannels(connected=connected or frozenset(
        {"mail", "message", "invite"}), owner_id=owner)
    reader = people if people is not None else memory
    directory = LedgerOutboundDirectory(
        senders=lambda: chans, sources=lambda: sources, memory=lambda: reader,
        storage=lambda: storage, clock=lambda: clock.now)
    return DirectoryWorld(clock, storage, sources, contacts, memory, chans, directory)


__all__ = ["T0", "DirectoryWorld", "FakeChannels", "StubPeople", "directory_world"]
