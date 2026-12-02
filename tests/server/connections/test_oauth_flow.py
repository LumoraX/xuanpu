"""授权流程的测试：PKCE、只存 state 的哈希、取出即删、重放过期换主人换浏览器、再连与增量。"""

from __future__ import annotations

import base64
import hashlib
import json
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlsplit

import pytest
from pydantic import ValidationError

from server.contexts.connections.adapters.documents import ConnectionDocuments
from server.contexts.connections.application.apps import AppResolver, ProviderNotConfigured
from server.contexts.connections.application.oauth import AttemptInvalid, OAuthFlow
from server.contexts.connections.domain.models import OAuthAttempt
from server.kernel.config import ServerConfig
from server.kernel.config_sections.connections import ConnectionsSection, OAuthAppSection
from server.kernel.errors import InvalidRequestError, SecretMissingError
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from server.kernel.storage.ports import Document

A, B = scope_for("own_a"), scope_for("own_b")
ATTEMPTS = "connections.oauth_attempt"
CONNECTIONS = "connections.connection"
KEY = base64.b64encode(b"k" * 32).decode()


def _sha(text: str) -> str:
    """sha256 十六进制。"""
    return hashlib.sha256(text.encode()).hexdigest()


def _query(url: str) -> dict[str, str]:
    """授权地址的查询参数。"""
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}


async def _conn_doc(world: Any, scope: Any, provider: str) -> Document:
    """读这家的连接文档。"""
    page = await world.storage.documents.query(scope, CONNECTIONS, where={"provider": provider})
    assert len(page.items) == 1
    doc: Document = page.items[0]
    return doc


def test_config_section_defaults_and_validation() -> None:
    """没写 ``v1.connections`` 时整份配置照常加载；密钥引用名要合规则。"""
    cfg = ServerConfig.model_validate({
        "data_dir": "/var/lib/xuanpu", "root_key_hash": "a" * 64,
        "master_keys": {"k1": KEY}, "primary_master_key": "k1", "v1": {"enabled": True}})
    sec = cfg.v1.connections
    assert sec == ConnectionsSection()
    assert (sec.redirect_base_url, sec.return_path, sec.app_secrets_tenant) == (
        None, "/more/connections", "platform")
    assert (sec.google, sec.feishu) == (None, None)
    assert (sec.http_timeout_seconds, sec.attempt_ttl_seconds, sec.refresh_lease_seconds) == (
        15.0, 300, 20.0)
    with pytest.raises(ValidationError):
        OAuthAppSection(client_id="", client_secret_ref="x")
    with pytest.raises(ValidationError):
        OAuthAppSection(client_id="c", client_secret_ref="Bad_Name")
    with pytest.raises(ValidationError):
        ConnectionsSection(attempt_ttl_seconds=0)
    for bad in ("xp.test", "ftp://xp.test", "https://", "https://xp test"):
        with pytest.raises(ValidationError):
            ConnectionsSection(redirect_base_url=bad)
    for good in ("https://xp.test", "http://127.0.0.1:8420/", "https://xp.test/base"):
        assert ConnectionsSection(redirect_base_url=good).redirect_base_url == good


async def test_start_builds_pkce_url_and_stores_hash_only(world: Any) -> None:
    """授权地址带 code_challenge 与 state；尝试文档 id 是 state 的哈希，文档里没有明文。"""
    url = await world.flow.start(A, "google", None, browser_hash="h1")
    q = _query(url)
    state, challenge = q["state"], q["code_challenge"]
    assert q["redirect_uri"] == "https://xp.test/v2/connections/google/callback"
    assert q["client_id"] == "g-client"
    aid = _sha(state)
    doc = await world.storage.documents.get(A, ATTEMPTS, aid)
    assert doc is not None
    verifier = await world.vault.get("own_a", f"conn-att-{aid[:40]}")
    dumped = json.dumps(doc.body)
    assert state not in dumped and verifier not in dumped
    expect = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
    assert challenge == expect.decode().rstrip("=")
    assert sorted(doc.body["kinds"]) == ["calendar", "contact", "todo"]
    assert doc.body["browser_hash"] == "h1"
    assert doc.label.sensitivity == "secret"


async def test_complete_creates_connection_and_first_primaries(world: Any) -> None:
    """第一家连上：ConnectionAdded 与三条 PrimaryChanged；令牌在保管库，文档里只有名字。"""
    url = await world.flow.start(A, "google", None, browser_hash="h1")
    state = _query(url)["state"]
    done = await world.flow.complete(A, "google", code="the-code", state=state,
                                     browser_hash="h1")
    assert done.created and done.ask_primary == ()
    added = await world.events(A, "connections.ConnectionAdded")
    assert added == [{"connection_id": done.connection_id, "provider": "google"}]
    changed = await world.events(A, "connections.PrimaryChanged")
    assert {c["kind"] for c in changed} == {"calendar", "todo", "contact"}
    assert all(c["connection_id"] == done.connection_id and c["previous"] is None
               for c in changed)
    doc = await _conn_doc(world, A, "google")
    ulid = done.connection_id.removeprefix("con_").lower()
    access, refresh = f"conn-{ulid}-access", f"conn-{ulid}-refresh"
    assert doc.body["secret_refs"] == [access, refresh]
    assert doc.body["status"] == "active"
    assert doc.body["account"] == "me@x.com"
    assert await world.vault.get("own_a", access) == "google-access-1"
    assert await world.vault.get("own_a", refresh) == "google-refresh-1"
    dumped = json.dumps(doc.body)
    assert "google-access-1" not in dumped and "google-refresh-1" not in dumped
    primary = await world.storage.documents.get(A, "connections.primary", "primary")
    assert primary.body == dict.fromkeys(("calendar", "todo", "contact"), done.connection_id)
    # 取出即删：尝试文档与 verifier 都没了
    assert await world.storage.documents.get(A, ATTEMPTS, _sha(state)) is None
    with pytest.raises(SecretMissingError):
        await world.vault.get("own_a", f"conn-att-{_sha(state)[:40]}")
    assert world.google.last_verifier is not None
    assert world.google.apps_seen[0].client_secret == "google-app-secret-value"


async def test_second_provider_asks_primary(world: Any) -> None:
    """第二家连上：问主人要不要换正本，正本不变。"""
    first = await world.connect(A, "google")
    second = await world.connect(A, "feishu")
    assert second.created
    assert second.ask_primary == ("calendar", "todo", "contact")
    primary = await world.storage.documents.get(A, "connections.primary", "primary")
    assert primary.body == dict.fromkeys(("calendar", "todo", "contact"), first.connection_id)
    assert len(await world.events(A, "connections.PrimaryChanged")) == 3
    assert len(await world.events(A, "connections.ConnectionAdded")) == 2


async def test_complete_rejects_replay_expired_and_foreign(world: Any) -> None:
    """重放、过期、换主人、换浏览器、换来源：一律 AttemptInvalid，换令牌只发生在成功那一次。"""
    flow = world.flow
    s1 = _query(await flow.start(A, "google", None, browser_hash="h1"))["state"]
    with pytest.raises(AttemptInvalid):  # 主人 B 拿 A 的 state
        await flow.complete(B, "google", code="c", state=s1, browser_hash="h1")
    done = await flow.complete(A, "google", code="c", state=s1, browser_hash="h1")
    assert done.created
    with pytest.raises(AttemptInvalid):  # 同一 state 第二次
        await flow.complete(A, "google", code="c", state=s1, browser_hash="h1")

    s2 = _query(await flow.start(A, "google", None, browser_hash="h1"))["state"]
    world.clock.advance(301)
    with pytest.raises(AttemptInvalid):  # 过期
        await flow.complete(A, "google", code="c", state=s2, browser_hash="h1")

    s3 = _query(await flow.start(A, "google", None, browser_hash="h1"))["state"]
    with pytest.raises(AttemptInvalid):  # Cookie 哈希不符
        await flow.complete(A, "google", code="c", state=s3, browser_hash="h2")
    with pytest.raises(AttemptInvalid):  # 不符之后已经用掉
        await flow.complete(A, "google", code="c", state=s3, browser_hash="h1")

    s4 = _query(await flow.start(A, "google", None, browser_hash="h1"))["state"]
    with pytest.raises(AttemptInvalid):  # 绑定了浏览器，回调却没带 Cookie
        await flow.complete(A, "google", code="c", state=s4, browser_hash=None)

    s5 = _query(await flow.start(A, "google", None, browser_hash=None))["state"]
    with pytest.raises(AttemptInvalid):  # 换了来源
        await flow.complete(A, "feishu", code="c", state=s5, browser_hash=None)
    with pytest.raises(AttemptInvalid):  # 根本没有这个 state
        await flow.complete(A, "google", code="c", state="nope", browser_hash=None)

    assert world.google.exchanged == 1 and world.feishu.exchanged == 0
    assert await world.vault.names("own_a") == sorted(
        f"conn-{done.connection_id.removeprefix('con_').lower()}-{k}"
        for k in ("access", "refresh"))
    assert (await world.storage.documents.query(A, ATTEMPTS)).items == []


async def test_start_sweeps_expired_attempts(world: Any) -> None:
    """发起新尝试时顺手删掉本主人过期的尝试与它的 verifier。"""
    old = _query(await world.flow.start(A, "google", None, browser_hash=None))["state"]
    world.clock.advance(301)
    await world.flow.start(A, "google", None, browser_hash=None)
    ids = [d.id for d in (await world.storage.documents.query(A, ATTEMPTS)).items]
    assert _sha(old) not in ids and len(ids) == 1
    assert len(await world.vault.names("own_a")) == 1


async def test_sweep_tolerates_concurrent_delete(world: Any,
                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    """清理过期尝试时它已被别人删掉（读完列表、删之前）：这次 start 照常成功。"""
    old = _query(await world.flow.start(A, "google", None, browser_hash=None))["state"]
    world.clock.advance(301)
    stale = await world.storage.documents.get(A, ATTEMPTS, _sha(old))
    assert stale is not None

    async def racing(self: ConnectionDocuments, docs: Any, scope: Any) -> Any:
        """先让「别人」删掉它，再把删之前读到的列表交给清理。"""
        async with world.storage.unit_of_work(A) as uow:
            await uow.documents.delete(A, ATTEMPTS, stale.id, expected_version=stale.version)
        return [(OAuthAttempt.from_body(stale.body, id=stale.id), stale.version)]

    monkeypatch.setattr(ConnectionDocuments, "attempts", racing)
    url = await world.flow.start(A, "google", None, browser_hash=None)
    assert _query(url)["state"]
    assert len((await world.storage.documents.query(A, ATTEMPTS)).items) == 1


async def test_reconnect_merges_grant_and_reactivates(world: Any) -> None:
    """needs_reauth 的连接再走一遍：回到 active、同一 id、不再发 ConnectionAdded。"""
    first = await world.connect(A, "google")
    await world.tokens.mark_needs_reauth(A, first.connection_id)
    assert (await _conn_doc(world, A, "google")).body["status"] == "needs_reauth"
    again = await world.connect(A, "google")
    assert again.connection_id == first.connection_id and not again.created
    assert again.ask_primary == ()
    doc = await _conn_doc(world, A, "google")
    assert doc.body["status"] == "active"
    ulid = first.connection_id.removeprefix("con_").lower()
    assert await world.vault.get("own_a", f"conn-{ulid}-access") == "google-access-2"
    assert len(await world.events(A, "connections.ConnectionAdded")) == 1
    assert len(await world.events(A, "connections.PrimaryChanged")) == 3


async def test_incremental_kinds_enable_mail(world: Any) -> None:
    """已连的再加 mail：申请范围含已授权的类，回调后 mail 授权并打开，范围合并。"""
    await world.connect(A, "google")
    url = await world.flow.start(A, "google", frozenset({"mail"}), browser_hash=None)
    assert world.google.last_scopes == (
        "google:calendar", "google:contact", "google:mail", "google:todo")
    done = await world.flow.complete(A, "google", code="c", state=_query(url)["state"],
                                     browser_hash=None)
    assert not done.created
    caps = {c["kind"]: c for c in (await _conn_doc(world, A, "google")).body["capabilities"]}
    assert caps["mail"]["granted"] and caps["mail"]["enabled"]
    assert not caps["doc"]["granted"] and not caps["doc"]["enabled"]
    scopes = (await _conn_doc(world, A, "google")).body["granted_scopes"]
    assert "google:mail" in scopes and "google:calendar" in scopes


async def test_start_rejects_unknown_kind(world: Any) -> None:
    """要的能力不在这家目录里：InvalidRequestError，不建尝试。"""
    with pytest.raises(InvalidRequestError):
        await world.flow.start(A, "google", frozenset({"message"}), browser_hash=None)
    assert (await world.storage.documents.query(A, ATTEMPTS)).items == []


async def test_provider_not_configured(world: Any, section_factory: Any) -> None:
    """没配那家、没配回调地址、保管库里缺应用 secret：ProviderNotConfigured，说清缺哪项。"""
    no_feishu = AppResolver(section_factory(feishu=None), lambda: world.vault)
    with pytest.raises(ProviderNotConfigured, match="v1.connections.feishu"):
        await no_feishu.app("feishu")
    no_base = AppResolver(section_factory(redirect_base_url=None), lambda: world.vault)
    with pytest.raises(ProviderNotConfigured, match="redirect_base_url"):
        await no_base.app("google")
    missing = section_factory(google=OAuthAppSection(client_id="g", client_secret_ref="nope"))
    with pytest.raises(ProviderNotConfigured, match="nope"):
        await AppResolver(missing, lambda: world.vault).app("google")
    assert ProviderNotConfigured.code == "provider_not_configured"
    assert ProviderNotConfigured.status == 409
    flow = OAuthFlow(storage=lambda: world.storage, vault=lambda: world.vault,
                     clients={"google": world.google, "feishu": world.feishu}, apps=no_feishu,
                     tokens=world.tokens, clock=world.clock, attempt_ttl_seconds=300)
    with pytest.raises(ProviderNotConfigured):
        await flow.start(A, "feishu", None, browser_hash=None)
    assert (await world.storage.documents.query(A, ATTEMPTS)).items == []


async def test_complete_code_rejected_is_attempt_invalid(world: Any) -> None:
    """对方拒绝授权码（invalid_grant）：抛 AttemptInvalid（固定的话，不带对方原话），不建连接。"""
    from plugins.connections._common.oauth import InvalidGrant
    from server.contexts.connections.application.oauth import CODE_REJECTED

    async def reject(*_: Any, **__: Any) -> Any:
        raise InvalidGrant("对方的原话：bad code xyz")

    world.google.exchange_code = reject
    state = _query(await world.flow.start(A, "google", None, browser_hash=None))["state"]
    with pytest.raises(AttemptInvalid) as caught:
        await world.flow.complete(A, "google", code="c", state=state, browser_hash=None)
    assert str(caught.value) == CODE_REJECTED and caught.value.__cause__ is None
    assert (await world.storage.documents.query(A, CONNECTIONS)).items == []
