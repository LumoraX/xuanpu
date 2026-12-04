"""飞书收件人的联系人号不透明（N1 稿第 6.1 节验收 #18 的认人一侧）。

飞书通讯录的外部 id 就是 ``open_id``（发消息的地址）。用真目录 ``LedgerOutboundDirectory`` 接进对外
上下文的测试台，管家给飞书里的「周明」发一条消息：发送器收到的是 ``ou_…``，事件载荷、拟稿与已发视图、
存储里的文档都搜不到 ``ou_``。
"""

from __future__ import annotations

import json
from typing import Any

from server.contexts.outbound.adapters.directory import LedgerOutboundDirectory
from tests.fakes.memory import FakeMemory
from tests.fakes.sources import FakeContacts, FakeSourceDirectory
from tests.server.outbound.channels import FakeChannels
from tests.server.outbound.rig import OWNER, Rig


class OpenIdContacts(FakeContacts):
    """外部 id 长得像飞书 ``open_id`` 的假通讯录。"""

    def _new_id(self) -> str:
        """``ou_`` 开头的新 id。"""
        return f"ou_{next(self._ids):032x}"


def _wire(rig: Rig) -> tuple[LedgerOutboundDirectory, OpenIdContacts, FakeChannels]:
    """给测试台换上真目录：飞书通讯录里有周明，发送器是假的。"""
    contacts = OpenIdContacts(source_id="feishu.contact")
    sources = FakeSourceDirectory()
    sources.connect("own_a", "contact", contacts, primary=True)
    contacts.seed(OWNER, name="周明", emails=("zhou@example.com",))
    channels = FakeChannels()
    memory = FakeMemory(rig.storage, clock=lambda: rig.clock.now)
    directory = LedgerOutboundDirectory(
        senders=lambda: channels, sources=lambda: sources, memory=lambda: memory,
        storage=lambda: rig.storage, clock=lambda: rig.clock.now)
    rig.directory = directory  # type: ignore[assignment]
    return directory, contacts, channels


async def _everything(rig: Rig) -> str:
    """这位主人的全部事件载荷、拟稿与已发视图、存储里的文档，摊成一段文字。"""
    events = [e.payload for e in await rig.storage.read(OWNER, limit=1000)]
    views: list[Any] = [await rig.bus.query(OWNER, name, {})
                        for name in ("outbound.drafts", "outbound.sent")]
    docs: list[Any] = []
    for collection in await rig.storage.collections(OWNER):
        page = await rig.storage.documents.query(OWNER, collection, limit=1000)
        docs.extend(repr(d) for d in page.items)
    return json.dumps([events, views, docs], ensure_ascii=False, default=str)


async def test_feishu_recipient_never_leaks_open_id() -> None:
    """一轮发送后：发送器拿到 ``ou_``；事件、视图、文档里 0 处 ``ou_``。"""
    rig = Rig()
    directory, _, channels = _wire(rig)
    [zhou] = await directory.resolve(OWNER, "周明", channel="message")
    assert zhou.address.startswith("ou_") and "ou_" not in zhou.contact_id
    draft_id = await rig.draft("周明，我晚十分钟到。", to=((zhou.contact_id, "老周"),))
    result = await rig.butler_send(draft_id)
    assert result.ok, result.reason
    [sent] = channels.message.sent
    assert sent.to.address == zhou.address
    dump = await _everything(rig)
    assert zhou.contact_id in dump
    assert "ou_" not in dump
