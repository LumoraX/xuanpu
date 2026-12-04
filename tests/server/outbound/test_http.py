"""对外的 HTTP 接口（N1 稿第 4 节，契约稿第 13.1 节）：视图形状逐字、版本冲突 409、没有 404、主人隔离、
段关着 404（验收 #20 的 HTTP 段）、发出去的没有撤回入口（验收 #15 后半）。

真治理接线（第二版表闸门、门后执行、撤回登记）+ 对外组合 + 补齐的假端口；对外目录用假的
``FakeOutboundDirectory``（经 ``overrides``）。
"""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import httpx
import pytest

import server.kernel.events.registry as event_registry
from server.api import create_app
from server.composition import Composer, gate, import_event_modules, outbound
from server.contexts.governance.adapters.documents import UNDOS
from server.contexts.memory.events import AssertionForgotten
from server.contexts.outbound.adapters.documents import OutboundDocuments
from server.contexts.outbound.domain.invitation import observe
from server.kernel.commands import CommandBus
from server.kernel.config import ServerConfig
from server.kernel.connectors.outbound import OutboundDirectory
from server.kernel.scope import EXTERNAL_LABEL
from server.kernel.storage.ports import Storage
from tests.fakes.composition import fake_ports
from tests.fakes.outbound import FakeContact, FakeOutboundDirectory
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Iterator


KEY = base64.b64encode(b"k" * 32).decode()
A = {"X-Test-Owner": "own_a"}
B = {"X-Test-Owner": "own_b"}
SA = scope_for("own_a")
ZHANG_ADDRESS = "zhang.wei@example.com"
DRAFT_KEYS = {"id", "version", "channel", "to", "cc", "subject", "body", "state",
              "decision_id", "wait_until", "on_silence", "sign_as", "created_at", "updated_at",
              "trust", "edited_by"}
INVITATION_KEYS = {"id", "source_id", "title", "start", "end", "organizer", "my_response",
                   "decision_id", "answered_basis"}
SENT_KEYS = {"id", "draft_id", "channel", "to", "sent_at", "basis", "grant_id", "signed_as",
             "receipt_ref"}


@pytest.fixture(autouse=True)
def _forgotten() -> Iterator[None]:
    """登记记忆线的「忘掉了」事件，免得组合时打警告。"""
    with pytest.MonkeyPatch.context() as mp:
        mp.setitem(event_registry._REGISTRY, "memory.AssertionForgotten", AssertionForgotten)
        yield


def _config(*, v2: bool = True, outbound: bool = True) -> ServerConfig:
    """测试认证开着；第二版与对外段按参数。"""
    return ServerConfig.model_validate({
        "data_dir": "/var/lib/xuanpu", "root_key_hash": "a" * 64, "master_keys": {"k1": KEY},
        "primary_master_key": "k1", "v1": {"enabled": True, "test_auth": True},
        "v2": {"enabled": v2, "outbound": {"enabled": outbound}}})


def _composer(**switches: bool) -> Composer:
    """真治理 + 对外组合 + 补齐的假端口；对外目录是假的（只给 A 一位老张）。

    补齐时不给 ``CommandBus``：收尾时由组合根按第二版自己造（带暂存与门后执行）。
    """
    cfg = _config(**switches)
    composer = Composer(cfg.v1, server=cfg, v2=cfg.v2)
    import_event_modules()
    if composer.v2_active("outbound"):
        composer.provide(OutboundDirectory, FakeOutboundDirectory(
            [FakeContact("张伟", ("老张",), address=ZHANG_ADDRESS)], owner_id="own_a"))
    gate.compose(composer)
    outbound.compose(composer)
    taken = set(composer.ports()) | composer.promised_ports() | {CommandBus}
    for port_type, impl in fake_ports(v2=composer.v2_active()).items():
        if port_type not in taken:
            composer.provide(port_type, impl)
    composer.finish()
    return composer


async def _client(world: Any, composer: Composer) -> httpx.AsyncClient:
    """挂好应用的客户端。"""
    transport = httpx.ASGITransport(app=create_app(world.platform, composer=composer))
    return httpx.AsyncClient(transport=transport, base_url="http://xuanpu")


@pytest.fixture
async def client(world: Any) -> AsyncIterator[httpx.AsyncClient]:
    """段开着的应用；``client.composer`` 是组合根。"""
    composer = _composer()
    async with await _client(world, composer) as http:
        http.composer = composer  # type: ignore[attr-defined]
        yield http


async def _create(http: httpx.AsyncClient, body: str = "老张，周五的会改到三点。") -> str:
    """主人在「更多」里拟一份消息稿，交回拟稿号。"""
    r = await http.post("/v2/commands/outbound.create_draft", headers=A, json={
        "channel": "message", "to": "fake.contact:1", "body": body})
    assert r.status_code == 200 and r.json()["ok"] is True, r.text
    return str(r.json()["data"]["draft_id"])


async def test_drafts_list_and_one_exact_shape(client: httpx.AsyncClient) -> None:
    """``GET /drafts`` 与 ``GET /drafts/{id}``：``DraftView`` 逐字段，不含地址。"""
    draft_id = await _create(client)
    listing = await client.get("/v2/outbound/drafts", headers=A)
    assert listing.status_code == 200 and set(listing.json()) == {"drafts"}
    [view] = listing.json()["drafts"]
    assert set(view) == DRAFT_KEYS
    assert view["to"] == [{"contact_id": "fake.contact:1", "name": "张伟"}]
    assert (view["id"], view["version"], view["state"]) == (draft_id, 1, "draft")
    one = await client.get(f"/v2/outbound/drafts/{draft_id}", headers=A)
    assert one.status_code == 200 and one.json() == view
    assert ZHANG_ADDRESS not in listing.text + one.text
    pending = await client.get("/v2/outbound/drafts?state=pending", headers=A)
    assert pending.json() == {"drafts": []}
    bad = await client.get("/v2/outbound/drafts?state=nope", headers=A)
    assert bad.status_code == 400


async def test_draft_not_found_and_isolated(client: httpx.AsyncClient) -> None:
    """没有的、别的主人的：404 ``draft_not_found``。"""
    draft_id = await _create(client)
    for path, headers in ((f"/v2/outbound/drafts/{draft_id}", B),
                          ("/v2/outbound/drafts/drf_nope", A)):
        r = await client.get(path, headers=headers)
        assert r.status_code == 404 and r.json()["error"]["code"] == "draft_not_found"
    put = await client.put(f"/v2/outbound/drafts/{draft_id}", headers=B,
                           json={"expected_version": 1, "body": "改"})
    assert put.status_code == 404
    assert (await client.get("/v2/outbound/drafts", headers=B)).json() == {"drafts": []}


async def test_put_edits_version_conflict_409(client: httpx.AsyncClient) -> None:
    """``PUT`` 经 ``outbound.edit_draft``：版本 1 → 2；再用版本 1 改 409 ``draft_conflict``；坏请求 400。"""
    draft_id = await _create(client)
    ok = await client.put(f"/v2/outbound/drafts/{draft_id}", headers=A,
                          json={"expected_version": 1, "body": "老张，改到四点。"})
    assert ok.status_code == 200 and ok.json()["ok"] is True, ok.text
    assert ok.json()["data"]["version"] == 2
    view = (await client.get(f"/v2/outbound/drafts/{draft_id}", headers=A)).json()
    assert (view["body"], view["version"], view["edited_by"]) == ("老张，改到四点。", 2, "owner")
    stale = await client.put(f"/v2/outbound/drafts/{draft_id}", headers=A,
                             json={"expected_version": 1, "body": "改回去"})
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "draft_conflict"
    extra = await client.put(f"/v2/outbound/drafts/{draft_id}", headers=A,
                             json={"expected_version": 2, "channel": "mail"})
    assert extra.status_code == 400


async def test_put_null_subject_clears_it(client: httpx.AsyncClient) -> None:
    """评审 #5：``PUT {subject: null}`` 清掉主题；没给的字段不动；``body: null`` 不许清空。"""
    r = await client.post("/v2/commands/outbound.create_draft", headers=A, json={
        "channel": "mail", "to": "fake.contact:1", "subject": "周报", "body": "见附表。"})
    draft_id = str(r.json()["data"]["draft_id"])
    put = await client.put(f"/v2/outbound/drafts/{draft_id}", headers=A,
                           json={"expected_version": 1, "subject": None})
    assert put.status_code == 200 and put.json()["ok"] is True, put.text
    view = (await client.get(f"/v2/outbound/drafts/{draft_id}", headers=A)).json()
    assert (view["subject"], view["body"], view["version"]) == (None, "见附表。", 2)
    empty = await client.put(f"/v2/outbound/drafts/{draft_id}", headers=A,
                             json={"expected_version": 2, "body": None})
    assert empty.json()["ok"] is False and "正文" in empty.json()["reason"]


async def test_sent_view_no_undo_entry(world: Any) -> None:
    """验收 #15 后半：主人直接发一条消息；``SentView`` 逐字段、只读、无地址；撤回列表里 0 条 outbound。"""
    composer = _composer()
    async with await _client(world, composer) as http:
        r = await http.post("/v2/commands/outbound.send_message", headers=A, json={
            "to": "fake.contact:1", "body": "老张，我晚十分钟到。"})
        assert r.status_code == 200 and r.json()["ok"] is True, r.text
        sent = await http.get("/v2/outbound/sent", headers=A)
        undo = await http.get("/v2/queries/governance.undoables", headers=A)
    assert sent.status_code == 200
    [view] = sent.json()["sent"]
    assert set(view) == SENT_KEYS
    assert (view["channel"], view["to"], view["basis"], view["signed_as"]) == (
        "message", ["张伟"], "owner_said", "owner")
    assert ZHANG_ADDRESS not in sent.text
    assert undo.json()["data"] == {"undoables": []}
    storage = composer.port(Storage)
    page = await storage.documents.query(SA, UNDOS, limit=100)
    assert [d for d in page.items if str(d.body.get("command", "")).startswith("outbound.")] == []


async def test_invitations_exact_shape(client: httpx.AsyncClient) -> None:
    """``GET /invitations``：``InvitationView`` 逐字段，按状态筛。"""
    storage = client.composer.port(Storage)  # type: ignore[attr-defined]
    now = datetime.now(UTC)
    start = now + timedelta(days=1)
    inv, _ = observe(None, source_id="google.calendar", external_id="ev1", title="周会",
                     start=start, end=start + timedelta(hours=1), organizer_id="fake.contact:1",
                     organizer_name="张伟", my_response="needs_action", label=EXTERNAL_LABEL,
                     now=now)
    async with storage.unit_of_work(SA) as uow:
        await OutboundDocuments(uow.documents).put_invitation(SA, inv, expected=None)
    r = await client.get("/v2/outbound/invitations?state=needs_action", headers=A)
    assert r.status_code == 200
    [view] = r.json()["invitations"]
    assert set(view) == INVITATION_KEYS
    assert view["organizer"] == {"contact_id": "fake.contact:1", "name": "张伟"}
    assert (view["my_response"], view["decision_id"], view["answered_basis"]) == (
        "needs_action", None, None)
    answered = await client.get("/v2/outbound/invitations?state=answered", headers=A)
    assert answered.json() == {"invitations": []}
    assert (await client.get("/v2/outbound/invitations", headers=B)).json() == {
        "invitations": []}


@pytest.mark.parametrize("switches", [{"v2": False}, {"outbound": False}])
async def test_segment_off_404(world: Any, switches: dict[str, bool]) -> None:
    """验收 #20 的 HTTP 段：第二版或对外段关着，``/v2/outbound/*`` 一律 404、没有 outbound 命令。"""
    composer = _composer(**switches)
    async with await _client(world, composer) as http:
        for method, path in (("GET", "/v2/outbound/drafts"), ("GET", "/v2/outbound/drafts/x"),
                             ("PUT", "/v2/outbound/drafts/x"),
                             ("GET", "/v2/outbound/invitations"),
                             ("GET", "/v2/outbound/sent")):
            r = await http.request(method, path, headers=A,
                                   content=json.dumps({"expected_version": 1}))
            assert r.status_code == 404, (method, path)
        forms = await http.get("/v2/forms", headers=A)
    assert not [f for f in forms.json()["forms"] if f["command"].startswith("outbound.")]
