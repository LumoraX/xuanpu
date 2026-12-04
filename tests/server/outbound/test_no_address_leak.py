"""地址不外泄与段关着（N1 稿第 6.1 节验收 #18、#20），在整机上查（见 ``e2e_world``）。

#18：一轮发送（主人原话直发一封邮件；管家拟的消息停在门前、主人经 HTTP 改稿再批准）之后，全部事件
载荷、存储里的全部文档（含判定留痕、拟稿、发送记账、暂存）、回复里的卡片、通知、``DraftView``、
``SentView``、日志（caplog，DEBUG 起全部）里搜收件地址（邮箱、飞书 ``open_id``）与 ``ou_`` 前缀，0 处
命中；而发送器确实拿到了这两个地址（不是没发）。补全 ``test_opaque_contacts``（只查了消息的
``open_id`` 与对外上下文自己的测试台）。

#20：``v2.enabled=false`` 与 ``v2.outbound.enabled=false`` 两种：``outbound.*`` 命令 0 个登记、
``/v2/outbound/*`` 404、管家这一轮给模型的工具里没有 ``outbound_*``（模型硬要调也发不出去）。
"""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Any

import pytest

from server.kernel.notify.ports import Notifier
from tests.server.outbound.e2e_world import HEADERS, OWNER_ID, ZHANG_EMAIL, e2e_world

if TYPE_CHECKING:
    from tests.server.outbound.e2e_world import E2EWorld

SAID = "跟老张说一声我晚十分钟到"


async def _documents(w: E2EWorld) -> list[str]:
    """这位主人存储里全部集合的全部文档（摊成文字）。"""
    docs: list[str] = []
    storage: Any = w.storage  # 内存存储另有按主人列集合的读法（端口上没有）
    for collection in await storage.collections(w.owner):
        page = await storage.documents.query(w.owner, collection, limit=1000)
        docs.extend(repr(d) for d in page.items)
    return docs


async def _views(w: E2EWorld) -> list[Any]:
    """HTTP 上的拟稿、已发、邀请视图，与查询总线上的同名查询。"""
    assert w.http is not None
    found: list[Any] = []
    for path in ("/v2/outbound/drafts", "/v2/outbound/sent", "/v2/outbound/invitations"):
        r = await w.http.get(path, headers=HEADERS)
        assert r.status_code == 200, (path, r.text)
        found.append(r.json())
    return found


async def _one_round(w: E2EWorld) -> list[Any]:
    """一轮发送：邮件直发、消息等我后主人改稿批准；交回这期间回复里的卡片。"""
    assert w.http is not None
    first = await w.say(SAID, ("outbound_send", {
        "channel": "mail", "to": ["老张"], "body": "老张，我晚十分钟到。",
        "if_no_reply": "skip"}))
    second = await w.say(SAID, ("outbound_send", {
        "channel": "message", "to": ["老张"], "body": "老张，我这边晚十分钟，九点十分到。",
        "if_no_reply": "skip"}))
    [requested] = await w.events("governance.DecisionRequested")
    draft_id = requested["draft_ref"]
    put = await w.http.put(f"/v2/outbound/drafts/{draft_id}", headers=HEADERS,
                           json={"expected_version": 1, "body": "老张，我晚十分钟，九点一刻到。"})
    assert put.status_code == 200, put.text
    ok = await w.http.post(f"/v2/decisions/{requested['decision_id']}", headers=HEADERS,
                           json={"approved": True})
    assert ok.status_code == 200, ok.text
    await w.settle()
    return [*first.reply.cards, *second.reply.cards]


async def test_addresses_never_leak(world: Any, caplog: pytest.LogCaptureFixture) -> None:
    """验收 #18：发送器拿到了邮箱与 ``open_id``；别处 0 处命中地址与 ``ou_``。"""
    caplog.set_level(logging.DEBUG)
    async with e2e_world(world.platform) as w:
        cards = await _one_round(w)
        [mail] = w.channels.mail.sent
        [message] = w.channels.message.sent
        assert [r.address for r in mail.to] == [ZHANG_EMAIL]
        open_id = message.to.address
        assert open_id.startswith("ou_")
        events = [e.payload for e in await w.envelopes()]
        assert {"outbound.Sent", "governance.DecisionRequested"} <= {
            e.type for e in await w.envelopes()}
        notifier: Any = w.composer.port(Notifier)  # 钉住的记录型通知
        notices = list(notifier.delivered(OWNER_ID))
        dump = json.dumps([events, await _documents(w), [repr(c) for c in cards],
                           [repr(n) for n in notices], await _views(w)],
                          ensure_ascii=False, default=str)
    logs = "\n".join(r.getMessage() for r in caplog.records)
    # 搜的东西是满的：联系人号（不透明）在视图与事件里，日志也确实记了
    assert message.to.contact_id in dump and len(dump) > 1000 and cards and caplog.records
    for needle in (ZHANG_EMAIL, open_id, "ou_"):
        assert needle not in dump, needle
        assert needle not in logs, needle


@pytest.mark.parametrize("switches", [{"v2": False}, {"outbound": False}],
                         ids=["v2-off", "outbound-off"])
async def test_segment_off(world: Any, switches: dict[str, bool]) -> None:
    """验收 #20：段关着——0 条 ``outbound.*`` 命令、``/v2/outbound/*`` 404、管家工具里没有
    ``outbound_*``；模型硬要调 ``outbound_send`` 也发不出去。"""
    async with e2e_world(world.platform, **switches) as w:
        assert w.http is not None
        assert [n for n in w.composer.commands() if n.startswith("outbound.")] == []
        assert [n for n in w.composer.queries() if n.startswith("outbound.")] == []
        for path in ("/v2/outbound/drafts", "/v2/outbound/sent", "/v2/outbound/invitations"):
            assert (await w.http.get(path, headers=HEADERS)).status_code == 404, path
        await w.say(SAID, ("outbound_send", {
            "channel": "message", "to": ["老张"], "body": "老张，我晚十分钟到。",
            "if_no_reply": "skip"}))
        assert w.model.offered and not [t for t in w.model.offered if t.startswith("outbound")]
        assert w.channels.message.sent == [] and w.channels.calls == []
