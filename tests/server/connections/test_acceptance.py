"""连接线的端到端验收：整条线接进组合根、真闸门，经 HTTP 与组合根交出的端口走。

对方是假 Google、假飞书、假 Brave（``httpx.MockTransport``），不出网。
"""

from __future__ import annotations

import inspect
import json
import logging
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, cast

import pytest

from server.kernel.commands import CommandBus
from server.kernel.connectors.sources import (
    EventDraft,
    OutwardNotAllowed,
    SearchUnavailable,
    WebSearch,
)
from server.kernel.models.ports import ModelGateway, UsageMeter, UsagePurpose
from tests.fakes.models import CONFIGURED, ScriptedModel, reply
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from server.kernel.connectors.sources import CalendarSource, MailReader, SelfMessenger
    from tests.fakes.models import FakeMeter
    from tests.server.connections.conftest import Rig

A = {"X-Test-Owner": "own_a"}
SA = scope_for("own_a")
WEEK_START = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
SECRET_FIELDS = ("code", "code_verifier", "refresh_token", "client_secret", "token")
"""对方换令牌、刷新、撤销请求里属于机密的字段。"""
MIN_SECRET = 8
"""防误中的下限：短于这个长度的值不扫（假服务发的令牌、校验串、密钥都远长于此）。"""


def _capture(caplog: pytest.LogCaptureFixture) -> None:
    """``server`` 与 ``plugins`` 下的日志从 DEBUG 起全收。"""
    caplog.set_level(logging.DEBUG, logger="server")
    caplog.set_level(logging.DEBUG, logger="plugins")


async def _vault_values(rig: Rig) -> set[str]:
    """保管库里此刻的全部取值（令牌、校验串、密钥、应用 secret）。"""
    values: set[str] = set()
    for tenant in ("own_a", "own_b", "platform"):
        for name in await rig.vault.names(tenant):
            values.add(await rig.vault.get(tenant, name))
    return values


def _wire_secrets(rig: Rig) -> set[str]:
    """对方那边见过的机密：发出的令牌、授权码、校验串、刷新令牌、应用 secret。"""
    found = {t for t in [*rig.google.tokens, *rig.feishu.tokens] if t.startswith("tok-")}
    found |= rig.feishu.tenant_tokens
    for form in [*rig.google.forms, *rig.feishu.forms]:
        found |= {str(form[k]) for k in SECRET_FIELDS if form.get(k)}
    return found


async def _dump(rig: Rig, caplog: pytest.LogCaptureFixture) -> str:
    """存储里全部文档体与事件载荷、闸门留痕查询结果、收到的日志，拼成一个串。"""
    storage = rig.storage
    parts: list[str] = []
    for owner, docs in storage.state.docs.items():
        parts += [f"{owner}:{key}:{json.dumps(doc.body, ensure_ascii=False)}"
                  for key, doc in docs.items()]
    for events in storage.state.events.values():
        parts += [f"{e.type}:{json.dumps(e.payload, ensure_ascii=False)}" for e in events]
    bus = cast("CommandBus", rig.composer.port(CommandBus))
    records = await bus.query(SA, "governance.records", {"limit": 200})
    parts.append(json.dumps(records, ensure_ascii=False, default=str))
    for record in caplog.records:
        parts.append(record.getMessage())
        if record.exc_info is not None:
            parts.append(logging.Formatter().formatException(record.exc_info))
    return "\n".join(parts)


async def test_no_secret_leaks_anywhere(rig: Rig, caplog: pytest.LogCaptureFixture) -> None:
    """验收 2：连接、刷新、读、写、断开各一遍后，文档、事件、留痕、日志里没有任何机密明文。"""
    _capture(caplog)
    secrets: set[str] = set(await _vault_values(rig))
    dumps: list[str] = []
    gid = await rig.connect("google")
    fid = await rig.connect("feishu")
    secrets |= await _vault_values(rig)
    dumps.append(await _dump(rig, caplog))
    rig.google.put_event("a@x.com", {
        "summary": "看牙", "start": {"dateTime": "2026-12-08T09:00:00+08:00"},
        "end": {"dateTime": "2026-12-08T10:00:00+08:00"}})
    cal = cast("CalendarSource", rig.directory.get("google.calendar"))
    span = {"start": WEEK_START, "end": WEEK_START + timedelta(days=7)}
    assert len(await cal.list_events(SA, **span)) == 1  # 读
    for token in [t for t in rig.google.tokens if t.startswith("tok-")]:
        rig.google.expire(token)
    assert len(await cal.list_events(SA, **span)) == 1  # 令牌被拒 → 刷新后再读
    assert any(f.get("grant_type") == "refresh_token" for f in rig.google.forms)
    secrets |= await _vault_values(rig)
    await cal.create_event(SA, EventDraft(title="自己跑步", start=WEEK_START,
                                          end=WEEK_START + timedelta(hours=1)))  # 写
    me = cast("SelfMessenger", rig.directory.get("feishu.self_message"))
    await me.send_to_self(SA, "提醒：明早看牙")  # 对外发声，只发给自己
    dumps.append(await _dump(rig, caplog))
    for cid in (gid, fid):
        assert (await rig.http.delete(f"/v2/connections/{cid}", headers=A)).json()["ok"]
    dumps.append(await _dump(rig, caplog))
    secrets |= _wire_secrets(rig)
    secrets = {s for s in secrets if len(s) >= MIN_SECRET}
    text = "\n".join(dumps)
    assert "读你的 Google 日历" in text and "connections.ConnectionRemoved" in text  # 扫到了留痕与事件
    assert any(s.startswith("tok-new-") for s in secrets) and "refresh-1" in secrets
    assert any(s.startswith("code-google") for s in secrets)
    verifiers = {str(f["code_verifier"]) for f in [*rig.google.forms, *rig.feishu.forms]
                 if f.get("code_verifier")}
    assert len(verifiers) == 2 and verifiers <= secrets  # 两家各一个 PKCE 校验串都在扫
    assert rig.feishu.tenant_tokens and rig.feishu.tenant_tokens <= secrets  # 应用令牌也在扫
    leaked = sorted(s for s in secrets if s in text)
    assert leaked == [], leaked
    assert await rig.vault.names("own_a") == []  # 断开之后不留孤儿密钥


async def test_long_mail_body_not_persisted(rig: Rig, caplog: pytest.LogCaptureFixture) -> None:
    """验收 6：读一封 5,000 字的邮件后，正文任意 50 字的连续片段都不在存储、事件、留痕、日志里。"""
    _capture(caplog)
    await rig.connect("google", capabilities=["mail"])
    body = "".join(chr(0x4E00 + (i * 7919) % 20000) for i in range(5000))
    mid = rig.google.put_message("a@x.com", subject="季度对账", body=body)
    mail = cast("MailReader", rig.directory.get("google.mail"))
    found = await mail.search(SA, "季度对账")
    one = await mail.get_summary(SA, mid)
    assert found and all(o.label.trust == "external" for o in [*found, one])
    assert body[:50] in one.summary  # 读回来的摘要确实有正文开头
    text = await _dump(rig, caplog)
    assert "读你的 Google 邮件" in text
    hits = [i for i in range(len(body) - 49) if body[i:i + 50] in text]
    assert hits == []


async def test_search_default_and_switch(rig: Rig) -> None:
    """验收 7：默认模型自带搜索打开；关掉抛 off；模型不带搜索抛 model_lacks_search；填密钥后走 Brave。"""
    assert (await rig.http.get("/v2/connections", headers=A)).json()["search"] == {
        "enabled": True, "provider": "search-model", "key_connection_id": None}
    web = cast("WebSearch", rig.composer.port(WebSearch))
    model = cast("ScriptedModel", rig.composer.port(ModelGateway))
    model.script.append(reply("明天晴。", citations=("https://w.example/a",)))
    found = await web.search(SA, "北京天气", purpose=UsagePurpose.VERIFICATION)
    assert [o.ref for o in found] == ["https://w.example/a"]
    off = await rig.http.post("/v2/commands/connections.set_search", headers=A,
                              json={"enabled": False})
    assert off.json()["ok"] is True
    with pytest.raises(SearchUnavailable) as caught:
        await web.search(SA, "北京天气", purpose=UsagePurpose.VERIFICATION)
    assert caught.value.reason == "off"
    assert (await rig.http.post("/v2/connections/search-model/start", headers=A)).json()["ok"]
    model.info = replace(CONFIGURED, supports_web_search=False)
    with pytest.raises(SearchUnavailable) as caught:
        await web.search(SA, "北京天气", purpose=UsagePurpose.VERIFICATION)
    assert caught.value.reason == "model_lacks_search"
    keyed = await rig.http.post("/v2/connections/search-key/start", headers=A,
                                json={"api_key": "brave-key"})
    assert keyed.json()["ok"] is True
    found = await web.search(SA, "北京天气", purpose=UsagePurpose.VERIFICATION)
    assert [o.ref for o in found] == ["https://w.example/bj", "https://b.example/x"]
    assert len(rig.brave.requests) == 1
    assert rig.brave.requests[0].headers["X-Subscription-Token"] == "brave-key"
    meter = cast("FakeMeter", rig.composer.port(UsageMeter))
    assert [(s.owner_id, s.provider) for s in meter.searches] == [("own_a", "search-key")]


async def test_owner_only_writes_through_directory(rig: Rig) -> None:
    """验收 4、5：建带别人的日程被拒且对方零次写；发给自己只发到主人自己的 open_id。"""
    await rig.connect("google")
    await rig.connect("feishu")
    cal = cast("CalendarSource", rig.directory.get("google.calendar"))
    with pytest.raises(OutwardNotAllowed):
        await cal.create_event(SA, EventDraft(
            title="约饭", start=WEEK_START, end=WEEK_START + timedelta(hours=1),
            attendees=("a@x.com", "friend@else.com")))
    assert rig.google.writes() == []
    other = rig.google.put_event("a@x.com", {
        "summary": "组会", "start": {"dateTime": "2026-12-08T09:00:00+08:00"},
        "end": {"dateTime": "2026-12-08T10:00:00+08:00"},
        "attendees": [{"email": "a@x.com", "self": True}, {"email": "boss@corp.com"}]})
    with pytest.raises(OutwardNotAllowed):
        await cal.delete_event(SA, other["id"])
    assert rig.google.writes() == [] and other["id"] in rig.google.box("a@x.com").events
    me = cast("SelfMessenger", rig.directory.get("feishu.self_message"))
    assert list(inspect.signature(me.send_to_self).parameters) == ["scope", "text"]
    await me.send_to_self(SA, "记得交房租")
    assert rig.feishu.messages_sent == [("ou_a", "记得交房租")]


async def test_two_calendars_primary_switch_and_undo(rig: Rig) -> None:
    """验收 8：两家日历先连的为准；PUT 改成另一家立刻生效并发事件；撤回改回原来那家。"""
    gid = await rig.connect("google")
    fid = await rig.connect("feishu")
    assert await rig.directory.primary(SA, "calendar") == "google.calendar"
    put = (await rig.http.put("/v2/connections/primary", headers=A,
                              json={"kind": "calendar", "connection_id": fid})).json()
    assert put["ok"] is True
    assert await rig.directory.primary(SA, "calendar") == "feishu.calendar"
    changed = [e.payload for e in await rig.storage.read(SA, types={"connections.PrimaryChanged"})]
    assert changed[-1] == {"kind": "calendar", "connection_id": fid, "previous": gid}
    undone = await rig.http.post(f"/v2/undo/{put['undo']['undo_id']}", headers=A)
    assert undone.status_code == 200 and undone.json()["ok"] is True, undone.text
    assert await rig.directory.primary(SA, "calendar") == "google.calendar"
    assert await rig.directory.sources(SA, "calendar") == ["google.calendar", "feishu.calendar"]
