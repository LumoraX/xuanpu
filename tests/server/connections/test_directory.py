"""``ConnectionDirectory``：正本、各类打开着的来源、取来源。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest

from server.contexts.connections.adapters.documents import ConnectionDocuments
from server.contexts.connections.application.directory import ConnectionDirectory
from server.contexts.connections.domain.models import Connection, Primaries
from server.contexts.connections.domain.rules import capabilities_for
from server.kernel.errors import NotFoundError
from server.kernel.storage.memory import MemoryStorage
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from server.contexts.connections.domain.models import CapabilityKind, ConnectionStatus, Provider
    from server.kernel.scope import Scope

DOCS = ConnectionDocuments()
T0 = datetime(2026, 11, 30, 8, 0, tzinfo=UTC)
A, B = scope_for("own_a"), scope_for("own_b")
ALL: frozenset[CapabilityKind] = frozenset(
    {"calendar", "todo", "contact", "mail", "doc", "message", "self_message"})


async def add(storage: MemoryStorage, scope: Scope, cid: str, provider: Provider, *,
              minutes: int, enabled: frozenset[CapabilityKind] = ALL,
              status: ConnectionStatus = "active") -> Connection:
    """写一个连接文档。"""
    conn = Connection(
        id=cid, provider=provider, account="me", owner_external_ids=(), status=status,
        capabilities=capabilities_for(provider, ALL, enabled), granted_scopes=(),
        secret_refs=(), connected_at=T0 + timedelta(minutes=minutes), last_ok_at=None)
    async with storage.unit_of_work(scope) as uow:
        await DOCS.put_connection(uow.documents, scope, conn, expected_version=None)
    return conn


async def set_primary(storage: MemoryStorage, scope: Scope, p: Primaries) -> None:
    """写正本文档。"""
    async with storage.unit_of_work(scope) as uow:
        await DOCS.put_primaries(uow.documents, scope, p, expected_version=None)


async def test_primary_and_sources_two_providers() -> None:
    """两家都连：正本给指定的一家，sources 按连接先后列两家。"""
    storage = MemoryStorage()
    await add(storage, A, "con_g", "google", minutes=0)
    await add(storage, A, "con_f", "feishu", minutes=5)
    await set_primary(storage, A, Primaries(calendar="con_f"))
    d = ConnectionDirectory(storage=lambda: storage, sources={})
    assert await d.primary(A, "calendar") == "feishu.calendar"
    assert await d.primary(A, "todo") is None
    assert await d.sources(A, "calendar") == ["google.calendar", "feishu.calendar"]
    assert await d.sources(A, "self_message") == ["feishu.self_message"]
    assert await d.sources(A, "mail") == ["google.mail", "feishu.mail"]


async def test_primary_gone_and_disabled_and_revoked() -> None:
    """正本连接已不在 -> None；没打开的类不列；revoked 不列；needs_reauth 照列。"""
    storage = MemoryStorage()
    await set_primary(storage, A, Primaries(calendar="con_gone"))
    d = ConnectionDirectory(storage=lambda: storage, sources={})
    assert await d.primary(A, "calendar") is None
    await add(storage, A, "con_g", "google", minutes=0, enabled=frozenset({"todo"}))
    await add(storage, A, "con_f", "feishu", minutes=1, status="needs_reauth")
    assert await d.sources(A, "calendar") == ["feishu.calendar"]
    assert await d.sources(A, "todo") == ["google.todo", "feishu.todo"]
    await add(storage, B, "con_r", "google", minutes=0, status="revoked")
    assert await d.sources(B, "calendar") == []


async def test_isolation() -> None:
    """别的主人的连接看不到。"""
    storage = MemoryStorage()
    await add(storage, A, "con_g", "google", minutes=0)
    await set_primary(storage, A, Primaries(calendar="con_g"))
    d = ConnectionDirectory(storage=lambda: storage, sources={})
    assert await d.sources(B, "calendar") == []
    assert await d.primary(B, "calendar") is None


def test_get_unknown_raises() -> None:
    """认识的返回，不认识抛 NotFoundError。"""
    storage = MemoryStorage()
    obj = object()
    d = ConnectionDirectory(storage=lambda: storage, sources={"google.calendar": obj})
    assert d.get("google.calendar") is obj
    with pytest.raises(NotFoundError):
        d.get("feishu.calendar")
