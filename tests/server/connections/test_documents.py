"""连接文档读写的测试（内存存储）。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from server.contexts.connections.adapters.documents import (
    ATTEMPTS,
    CONNECTIONS,
    ConnectionDocuments,
)
from server.contexts.connections.domain.models import (
    Connection,
    OAuthAttempt,
    Primaries,
    SearchSettings,
)
from server.contexts.connections.domain.rules import DEFAULT_KINDS, capabilities_for
from server.kernel.storage.memory import MemoryStorage
from tests.fakes.scope import scope_for

T0 = datetime(2026, 11, 30, 8, 0, tzinfo=UTC)
DOCS = ConnectionDocuments()


def _conn(cid: str, provider: str, at: datetime) -> Connection:
    """造一个连接。"""
    kinds = DEFAULT_KINDS[provider]  # type: ignore[index]
    return Connection(
        id=cid, provider=provider, account="a@x.com", owner_external_ids=("a@x.com",),  # type: ignore[arg-type]
        status="active", capabilities=capabilities_for(provider, kinds, kinds),  # type: ignore[arg-type]
        granted_scopes=("s",), secret_refs=(), connected_at=at, last_ok_at=None)


async def test_search_default_when_absent() -> None:
    """没有搜索文档：默认设置与 None；写后读回。"""
    store, scope = MemoryStorage(), scope_for()
    assert await DOCS.search(store.documents, scope) == (SearchSettings(), None)
    async with store.unit_of_work(scope) as uow:
        v = await DOCS.put_search(uow.documents, scope, SearchSettings(False, "search-key"),
                                  expected_version=None)
    assert await DOCS.search(store.documents, scope) == (SearchSettings(False, "search-key"), v)


async def test_connections_crud_and_order() -> None:
    """连接按 connected_at 升序；按 provider 找；按版本删。"""
    store, scope = MemoryStorage(), scope_for()
    later = _conn("con_b", "feishu", T0 + timedelta(hours=1))
    early = _conn("con_a", "google", T0)
    async with store.unit_of_work(scope) as uow:
        await DOCS.put_connection(uow.documents, scope, later, expected_version=None)
        v = await DOCS.put_connection(uow.documents, scope, early, expected_version=None)
    assert [c.id for c in await DOCS.connections(store.documents, scope)] == ["con_a", "con_b"]
    assert await DOCS.by_provider(store.documents, scope, "feishu") == (later, 1)
    assert await DOCS.by_provider(store.documents, scope, "search-key") is None
    assert await DOCS.connection(store.documents, scope, "con_a") == (early, v)
    async with store.unit_of_work(scope) as uow:
        await DOCS.delete_connection(uow.documents, scope, "con_a", expected_version=v)
    assert await DOCS.connection(store.documents, scope, "con_a") is None


async def test_primaries_roundtrip() -> None:
    """正本：没有文档给空与 None，写后读回。"""
    store, scope = MemoryStorage(), scope_for()
    assert await DOCS.primaries(store.documents, scope) == (Primaries(), None)
    async with store.unit_of_work(scope) as uow:
        v = await DOCS.put_primaries(uow.documents, scope, Primaries("con_a"), expected_version=None)
    assert await DOCS.primaries(store.documents, scope) == (Primaries("con_a"), v)


async def test_owner_isolation() -> None:
    """A 写的连接，B 用同 id 读不到。"""
    store, a, b = MemoryStorage(), scope_for("own_a"), scope_for("own_b")
    async with store.unit_of_work(a) as uow:
        await DOCS.put_connection(uow.documents, a, _conn("con_x", "google", T0),
                                  expected_version=None)
    assert await DOCS.connection(store.documents, b, "con_x") is None
    assert await DOCS.by_provider(store.documents, b, "google") is None
    assert await DOCS.connections(store.documents, b) == []


async def test_attempt_label_is_secret() -> None:
    """授权尝试带 secret 敏感度标签；读写与列表正常。"""
    store, scope = MemoryStorage(), scope_for()
    att = OAuthAttempt("h1", "google", ("calendar",), None, T0, T0 + timedelta(minutes=10))
    async with store.unit_of_work(scope) as uow:
        v = await DOCS.put_attempt(uow.documents, scope, att, expected_version=None)
    doc = await store.documents.get(scope, ATTEMPTS, "h1")
    assert doc is not None and doc.label.sensitivity == "secret"
    assert doc.label.trust == "owner"
    conn_doc_label = None
    async with store.unit_of_work(scope) as uow:
        await DOCS.put_connection(uow.documents, scope, _conn("con_x", "google", T0),
                                  expected_version=None)
    d2 = await store.documents.get(scope, CONNECTIONS, "con_x")
    conn_doc_label = d2.label if d2 else None
    assert conn_doc_label is not None and conn_doc_label.sensitivity == "normal"
    assert await DOCS.attempt(store.documents, scope, "h1") == (att, v)
    assert await DOCS.attempts(store.documents, scope) == [(att, v)]
    async with store.unit_of_work(scope) as uow:
        await DOCS.delete_attempt(uow.documents, scope, "h1", expected_version=v)
    assert await DOCS.attempt(store.documents, scope, "h1") is None
