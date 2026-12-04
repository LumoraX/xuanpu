"""对外目录 ``LedgerOutboundDirectory``（N1 稿第 4、5.6 节）：认人、选哪一家、交出记过账的发送端口。

**认人**（``resolve``）：候选来自两处，按地址去重（同一个人在两处只算一个）：

1. 连接通讯录（``SourceDirectory`` 里这位主人打开着的 ``contact`` 来源，``ContactSource.list_contacts``）
   名字归一后全等的；``contact_id`` 是不透明的 ``<source_id>:h<sha256(主人 id、外部 id)[:20]>``——
   飞书的外部 id 就是 ``open_id``（发消息的地址），Google 的是 ``people/c…``，规则统一都不透明，
   地址与外部 id 一律不进事件、视图与留痕（验收 #18）。按号取人（``get``）先看进程内的反查表（认人、
   认组织者时记下号到外部 id 的对应），有就按外部 id 到通讯录现查这个人；没有（进程重启过）就把这位
   主人打开着的那个通讯录列一遍、按同一规则算号比对。反查表只在内存里，不落库、不导出。读通讯录经组合根交出的来源，连接侧已经包了闸（读也留痕），这里
   不另过闸；
2. 记忆里 ``kind=person`` 的实体（只经 ``MemoryApi``），名字或别名归一后全等的；联系方式只认
   ``provenance ∈ {owner_said, verified}`` 的 ``contact.email``——外来内容写进记忆的地址不能拿来发信。

渠道：``message`` 只认飞书通讯录（要 ``open_id``），记忆实体的名字与别名可以桥过去（实体「老张」别名
「张伟」→ 查飞书「张伟」）；``mail`` 只认邮箱；``invite`` 先邮箱、没有邮箱的飞书联系人用 ``open_id``。
名字归一用 ``normalize_name``（NFKC、去首尾空白、``casefold``），不做模糊匹配。同一（主人、隔间、
称呼、渠道）60 秒内缓存（时钟注入），免得建稿与核「主人说的」各读一遍通讯录。主人之间隔离：来源只看
这位主人打开着的，记忆按作用域读。

**选哪一家**：发消息只有飞书；发邀请用主日历那一家（``SourceDirectory.primary(scope, "calendar")``）；
回邀请用邀请来的那一家；发信用先连上且开了发信的那一家（协议的 ``mail(scope)`` 不带原邮件，回复也
走这一家）。都由连接侧的 ``ChannelSenders`` 挑，交回 ``None`` 就抛 ``ChannelNotConnected``。

交出的每个发送端口都包了记账（``adapters/ledger.py``）。地址只在出口用：不进日志、不进记录。
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass, field
from datetime import timedelta
from typing import TYPE_CHECKING, cast

from server.contexts.outbound.adapters.ledger import (
    LedgeredInviteResponder,
    LedgeredInviteSender,
    LedgeredMailSender,
    LedgeredMessageSender,
    SendLedger,
)
from server.kernel.connectors.outbound import ChannelNotConnected, Recipient, normalize_name

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from server.contexts.memory.api import Entity, MemoryApi
    from server.contexts.outbound.application.ports import ChannelSenders
    from server.kernel.connectors.outbound import (
        InviteResponder,
        InviteSender,
        MailSender,
        MessageSender,
        OutboundChannel,
    )
    from server.kernel.connectors.sources import Contact, ContactSource, SourceDirectory
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import Storage

logger = logging.getLogger(__name__)

TRUSTED = frozenset({"owner_said", "verified"})
"""记忆里能拿来发信的地址出处。"""

EMAIL_PREDICATE = "contact.email"
"""记忆里邮箱的谓词。"""

MESSAGE_PROVIDER = "feishu"
"""发消息只有这一家（要 ``open_id``）。"""

SEARCH_LIMIT = 50
"""每处每次最多看多少个同名候选。"""

SCAN_LIMIT = 2000
"""反查表没有时，现查一个通讯录最多列多少人。"""

HASH_CHARS = 20
"""不透明联系人号里摘要的位数（十六进制）。"""

IndexKey = tuple[str, str]
"""反查表的键：（主人，不透明联系人号）。"""

REF_LIMIT = 10000
"""反查表最多记多少个号；满了扔最早记的。"""

CacheKey = tuple[str, str, str, str]
"""缓存键：（主人，隔间，归一后的称呼，渠道或 ``*``）。"""


def _provider(source_id: str) -> str:
    """来源 id（``feishu.contact``）里的那一家。"""
    return source_id.split(".", 1)[0]


def contact_ref(owner_id: str, source_id: str, external_id: str) -> str:
    """通讯录里一个人的不透明联系人号：``<source_id>:h<sha256(主人 id、外部 id)[:20]>``。

    外部 id 不出现在号里（飞书的外部 id 就是 ``open_id``）；摘要带主人 id，别的主人算不出同一个号。
    """
    digest = hashlib.sha256(f"{owner_id}\0{source_id}\0{external_id}".encode()).hexdigest()
    return f"{source_id}:h{digest[:HASH_CHARS]}"


def _contact_recipient(owner_id: str, source_id: str, contact: Contact,
                       channel: OutboundChannel | None) -> Recipient | None:
    """通讯录里的一个人在这个渠道上的收件人；这个渠道上没有地址为 ``None``。"""
    contact_id = contact_ref(owner_id, source_id, contact.external_id)
    email = contact.emails[0] if contact.emails else None
    open_id = contact.external_id if _provider(source_id) == MESSAGE_PROVIDER else None
    if channel == "message":
        address = open_id
    elif channel == "mail":
        address = email
    else:
        address = email or open_id
    return None if address is None else Recipient(contact_id, contact.name, address)


def _names(entity: Entity) -> tuple[str, ...]:
    """实体的名字与别名。"""
    return (entity.name, *entity.aliases)


def _dedupe(found: list[Recipient]) -> list[Recipient]:
    """按地址去重、再按联系人号去重，保留先出现的。"""
    seen_addresses: set[str] = set()
    seen_ids: set[str] = set()
    out: list[Recipient] = []
    for r in found:
        key = r.address.casefold()
        if key in seen_addresses or r.contact_id in seen_ids:
            continue
        seen_addresses.add(key)
        seen_ids.add(r.contact_id)
        out.append(r)
    return out


@dataclass
class _Cache:
    """认人结果的短缓存（时钟注入）。"""

    clock: Callable[[], datetime]
    seconds: int
    items: dict[CacheKey, tuple[datetime, list[Recipient]]] = field(default_factory=dict)

    def get(self, key: CacheKey) -> list[Recipient] | None:
        """还没过期的缓存；没有为 ``None``。"""
        hit = self.items.get(key)
        if hit is None or hit[0] <= self.clock():
            return None
        return list(hit[1])

    def put(self, key: CacheKey, value: list[Recipient]) -> None:
        """记下一次结果，顺手扔掉过期的。"""
        if self.seconds <= 0:
            return
        now = self.clock()
        self.items = {k: v for k, v in self.items.items() if v[0] > now}
        self.items[key] = (now + timedelta(seconds=self.seconds), list(value))


class LedgerOutboundDirectory:
    """``OutboundDirectory`` 的真实现；见模块说明。"""

    def __init__(self, *, senders: Callable[[], ChannelSenders | None],
                 sources: Callable[[], SourceDirectory], memory: Callable[[], MemoryApi],
                 storage: Callable[[], Storage], clock: Callable[[], datetime],
                 cache_seconds: int = 60) -> None:
        """注入连接侧的发送器（没接上交回 ``None``）、来源目录、记忆、存储与时钟（都延迟取）。"""
        self._senders = senders
        self._sources = sources
        self._memory = memory
        self._ledger = SendLedger(storage=storage, clock=clock)
        self._cache = _Cache(clock, cache_seconds)
        self._refs: dict[IndexKey, str] = {}

    def _recipient(self, scope: Scope, source_id: str, contact: Contact,
                   channel: OutboundChannel | None) -> Recipient | None:
        """通讯录里的人在这个渠道上的收件人，顺手把不透明号记进反查表（只在内存里）。"""
        recipient = _contact_recipient(scope.owner_id, source_id, contact, channel)
        if recipient is not None:
            key = (scope.owner_id, recipient.contact_id)
            self._refs.pop(key, None)
            self._refs[key] = contact.external_id
            while len(self._refs) > REF_LIMIT:
                self._refs.pop(next(iter(self._refs)))
        return recipient

    # ---- 认人 ----

    async def resolve(self, scope: Scope, name: str, *,
                      channel: OutboundChannel | None) -> list[Recipient]:
        """按称呼找候选（0..n 个）：名字或别名归一后全等，按地址去重。"""
        key_name = normalize_name(name)
        if not key_name:
            return []
        key: CacheKey = (scope.owner_id, str(scope.compartment), key_name, channel or "*")
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        found = await self._contacts_named(scope, name, channel)
        for entity in await self._people_named(scope, name):
            found.extend(await self._entity_recipients(scope, entity, channel))
        result = _dedupe(found)
        self._cache.put(key, result)
        return result

    async def get(self, scope: Scope, contact_id: str, *,
                  channel: OutboundChannel) -> Recipient | None:
        """按联系人号取这个渠道上的收件人；不认识、别的主人的、这个渠道上没地址都是 ``None``。"""
        source_id, sep, ref = contact_id.partition(":")
        if sep and "." in source_id:
            if not ref.startswith("h"):
                return None
            return await self._contact_by_id(scope, source_id, contact_id, channel)
        entity = await self._memory().entity(scope, contact_id)
        if entity is None or entity.kind != "person":
            return None
        found = await self._entity_recipients(scope, entity, channel)
        # 记忆实体只对应一个人：桥到多个飞书同名联系人时说不准是谁，不猜
        return found[0] if len(found) == 1 else None

    async def identify(self, scope: Scope, address: str) -> Recipient | None:
        """按地址（邮箱或飞书 ``open_id``）认出是谁：先通讯录、再记忆；认不出为 ``None``。

        给收到的邀请认组织者用（N1 稿第 5.5 节）；地址只在这里比对，不存、不记日志。
        """
        wanted = address.strip().casefold()
        if not wanted:
            return None
        for source_id in await self._sources().sources(scope, "contact"):
            found = await self._contact_by_address(scope, source_id, address.strip(), wanted)
            if found is not None:
                return found
        return await self._entity_by_email(scope, wanted)

    async def _contact_by_address(self, scope: Scope, source_id: str, address: str,
                                  wanted: str) -> Recipient | None:
        """一个通讯录里按地址找人：不像邮箱的在飞书里按 ``open_id`` 直接取，否则按邮箱查。"""
        source = cast("ContactSource", self._sources().get(source_id))
        if "@" not in address:
            if _provider(source_id) != MESSAGE_PROVIDER:
                return None
            contact = await source.get_contact(scope, address)
            return None if contact is None else self._recipient(scope, source_id, contact, None)
        for contact in await source.list_contacts(scope, query=address, limit=SEARCH_LIMIT):
            if wanted in {e.casefold() for e in contact.emails}:
                return self._recipient(scope, source_id, contact, None)
        return None

    async def _contacts_named(self, scope: Scope, name: str,
                              channel: OutboundChannel | None) -> list[Recipient]:
        """通讯录里名字归一后全等的人在这个渠道上的收件人。"""
        out: list[Recipient] = []
        for source_id, contact in await self._contacts(scope, name):
            recipient = self._recipient(scope, source_id, contact, channel)
            if recipient is not None:
                out.append(recipient)
        return out

    async def _contacts(self, scope: Scope, name: str, *,
                        provider: str | None = None) -> list[tuple[str, Contact]]:
        """这位主人打开着的通讯录里名字归一后全等的人；给了 ``provider`` 只看那一家。"""
        wanted = normalize_name(name)
        out: list[tuple[str, Contact]] = []
        for source_id in await self._sources().sources(scope, "contact"):
            if provider is not None and _provider(source_id) != provider:
                continue
            source = cast("ContactSource", self._sources().get(source_id))
            for contact in await source.list_contacts(scope, query=name.strip(),
                                                      limit=SEARCH_LIMIT):
                if normalize_name(contact.name) == wanted:
                    out.append((source_id, contact))
        return out

    async def _contact_by_id(self, scope: Scope, source_id: str, contact_id: str,
                             channel: OutboundChannel) -> Recipient | None:
        """按不透明联系人号取人；来源不是这位主人打开着的就当不认识。

        反查表里有就按外部 id 现查这个人；没有（进程重启过、号是别处来的）就把这个通讯录列一遍，
        按同一规则算号比对。
        """
        if source_id not in await self._sources().sources(scope, "contact"):
            return None
        source = cast("ContactSource", self._sources().get(source_id))
        external_id = self._refs.get((scope.owner_id, contact_id))
        if external_id is not None:
            contact = await source.get_contact(scope, external_id)
            return None if contact is None else self._recipient(scope, source_id, contact,
                                                                 channel)
        for contact in await source.list_contacts(scope, limit=SCAN_LIMIT):
            if contact_ref(scope.owner_id, source_id, contact.external_id) == contact_id:
                return self._recipient(scope, source_id, contact, channel)
        return None

    async def _people_named(self, scope: Scope, name: str) -> list[Entity]:
        """记忆里名字或别名归一后全等的人。"""
        wanted = normalize_name(name)
        found = await self._memory().entities(scope, kind="person", q=name.strip(),
                                              limit=SEARCH_LIMIT)
        return [e for e in found if any(normalize_name(n) == wanted for n in _names(e))]

    async def _trusted_emails(self, scope: Scope, entity_id: str) -> list[str]:
        """实体身上主人说过或证实过的邮箱，先记的在前。"""
        found = await self._memory().find(scope, subject=entity_id, limit=SEARCH_LIMIT)
        return [a.value.strip() for a in found
                if a.predicate == EMAIL_PREDICATE and a.provenance in TRUSTED
                and a.value.strip()]

    async def _entity_recipients(self, scope: Scope, entity: Entity,
                                 channel: OutboundChannel | None) -> list[Recipient]:
        """记忆实体在这个渠道上的收件人：邮箱用它自己的号；发消息桥到飞书同名联系人。"""
        out: list[Recipient] = []
        if channel != "message":
            emails = await self._trusted_emails(scope, entity.id)
            if emails:
                out.append(Recipient(entity.id, entity.name, emails[0]))
        if channel == "message" or (channel is None and not out):
            for alias in _names(entity):
                for source_id, contact in await self._contacts(scope, alias,
                                                               provider=MESSAGE_PROVIDER):
                    recipient = self._recipient(scope, source_id, contact, "message")
                    if recipient is not None:
                        out.append(recipient)
        return _dedupe(out)

    async def _entity_by_email(self, scope: Scope, wanted: str) -> Recipient | None:
        """记忆里主人说过或证实过这个邮箱的那个人。"""
        found = await self._memory().find(scope, text=wanted, limit=SEARCH_LIMIT)
        for a in found:
            if (a.predicate == EMAIL_PREDICATE and a.provenance in TRUSTED
                    and a.value.strip().casefold() == wanted and isinstance(a.subject, str)):
                entity = await self._memory().entity(scope, a.subject)
                if entity is not None and entity.kind == "person":
                    return Recipient(entity.id, entity.name, a.value.strip())
        return None

    # ---- 选哪一家 ----

    def _channels(self, channel: OutboundChannel) -> ChannelSenders:
        """连接侧的发送器；没接上抛 ``ChannelNotConnected``。"""
        senders = self._senders()
        if senders is None:
            raise ChannelNotConnected(channel, "连接侧的发送器还没接上")
        return senders

    async def mail(self, scope: Scope) -> MailSender:
        """先连上且开了发信的那一家。"""
        inner = await self._channels("mail").mail_sender(scope, source_id=None)
        if inner is None:
            raise ChannelNotConnected("mail", "先在「更多 › 连接」里打开发邮件")
        return LedgeredMailSender(inner, self._ledger)

    async def messages(self, scope: Scope) -> MessageSender:
        """飞书发消息。"""
        inner = await self._channels("message").message_sender(scope)
        if inner is None:
            raise ChannelNotConnected("message", "先在「更多 › 连接」里打开飞书发消息")
        return LedgeredMessageSender(inner, self._ledger)

    async def invites(self, scope: Scope) -> InviteSender:
        """主日历那一家发邀请。"""
        primary = await self._sources().primary(scope, "calendar")
        inner = None if primary is None else await self._channels("invite").invite_sender(
            scope, source_id=primary)
        if inner is None:
            raise ChannelNotConnected("invite", "先在「更多 › 连接」里打开主日历的发邀请")
        return LedgeredInviteSender(inner, self._ledger)

    async def responder(self, scope: Scope, source_id: str) -> InviteResponder:
        """邀请来的那一家回邀请。"""
        inner = await self._channels("invite").invite_responder(scope, source_id=source_id)
        if inner is None:
            raise ChannelNotConnected("invite", "先在「更多 › 连接」里打开这个日历的发邀请")
        return LedgeredInviteResponder(inner, self._ledger)


__all__ = ["EMAIL_PREDICATE", "TRUSTED", "LedgerOutboundDirectory", "contact_ref"]
