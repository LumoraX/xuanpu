"""进化流水线真实现（``EvolutionService``）过 ``EvolutionContract``：内存、SQLite、Postgres 三份存储各跑一遍。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Literal

import pytest

from server.contexts.evolution.v3.application.gate_runner import L3EvalOutcome
from server.contexts.evolution.v3.application.service import EvolutionService
from server.contexts.memory.application.service import MemoryService
from server.contexts.steward.domain.messages import Message, MessagePage
from server.kernel.scope import OWNER_LABEL
from server.kernel.storage.memory import MemoryStorage
from server.kernel.storage.sqlite import SqliteStorage
from tests.contracts.evolution_suite import T0, EvolutionContract, EvolutionHarness
from tests.contracts.test_storage_postgres import pg_storage
from tests.fakes.owner import FakeOwnerProfiles
from tests.fakes.plugins import FakeOwnerPluginHost, FakeSandboxTestRunner

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable, Mapping, Sequence
    from pathlib import Path

    from server.contexts.evolution.api import CapabilityKind
    from server.contexts.steward.api import ConversationReply, UploadedFile
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import Storage
    from spec.plugin import PluginManifestV1
    from tests.fakes.evolution import L3Outcome


class _StubL3Runner:
    """将契约套件给定的 ``L3Outcome`` 适配为 ``L3EvalRunner``。"""

    def __init__(self, outcome: L3Outcome) -> None:
        """保存契约用例给定的 L3 结果。"""
        self._outcome = outcome

    async def evaluate(
        self,
        scope: Scope,
        *,
        plugin_id: str,
        kind: CapabilityKind,
        manifest: PluginManifestV1,
        files: Mapping[str, str],
    ) -> L3EvalOutcome:
        """直接返回预设的 L3 评测结果。"""
        del scope, plugin_id, kind, manifest, files
        return L3EvalOutcome(
            closure=self._outcome.closure,
            over_proactive=self._outcome.over_proactive,
            incidents=self._outcome.incidents,
        )


class _InMemoryConversation:
    """按主人分表的轻量 ``ConversationApi`` 测试桩（供契约套件 ``add_message`` 布置）。"""

    def __init__(self) -> None:
        """初始化各主人的消息列表。"""
        self._by_owner: dict[str, list[Message]] = {}

    async def add(
        self, scope: Scope, message_id: str, role: Literal["owner", "butler"], text: str,
    ) -> None:
        """向本主人对话追加一条消息。"""
        bucket = self._by_owner.setdefault(str(scope.owner_id), [])
        bucket.append(Message(
            id=message_id,
            role=role,
            text=text,
            at=datetime(2026, 12, 7, 9, len(bucket), tzinfo=UTC),
            attachments=(),
            commission_ids=(),
            cards=(),
            label=OWNER_LABEL,
            n=len(bucket) + 1,
        ))

    async def receive(
        self, scope: Scope, *, request_id: str, text: str, files: Sequence[UploadedFile] = (),
    ) -> ConversationReply:
        """契约测试不经此入口。"""
        raise NotImplementedError

    async def say(
        self, scope: Scope, text: str, *, request_id: str, files: Sequence[UploadedFile] = (),
    ) -> ConversationReply:
        """契约测试不经此入口。"""
        raise NotImplementedError

    async def soul_is_default(self, scope: Scope) -> bool:
        """默认魂。"""
        del scope
        return True

    async def history(self, scope: Scope, *, before: str | None, limit: int) -> MessagePage:
        """按时间正序分页返回本主人的消息。"""
        msgs = self._by_owner.get(str(scope.owner_id), [])
        if before is not None:
            idx = next((i for i, m in enumerate(msgs) if m.id == before), 0)
            msgs = msgs[:idx]
        chunk = msgs[-limit:]
        next_before = chunk[0].id if len(msgs) > len(chunk) and chunk else None
        return MessagePage(items=tuple(chunk), next_before=next_before)


class _EvolutionBase(EvolutionContract):
    """三份存储共用的契约钩子：真 ``EvolutionService`` + 真 ``MemoryService``。"""

    storage: Storage

    def make_evolution(
        self, clock: Callable[[], datetime], *, l3: L3Outcome,
    ) -> EvolutionHarness:
        """在 ``self.storage`` 上装配 ``EvolutionService``。"""
        storage = self.storage
        memory = MemoryService(storage=lambda: storage, clock=clock)
        profiles = FakeOwnerProfiles()
        plugin_host = FakeOwnerPluginHost(clock, official_keys=())
        sandbox = FakeSandboxTestRunner()
        conv = _InMemoryConversation()
        service = EvolutionService(
            storage=lambda: storage,
            plugin_host=lambda: plugin_host,
            sandbox_runner=lambda: sandbox,
            memory=lambda: memory,
            profiles=lambda: profiles,
            conversation=lambda: conv,
            clock=clock,
            l3_runner=_StubL3Runner(l3),
        )

        async def remember(
            scope: Scope,
            *,
            people: Sequence[str] = (),
            organizations: Sequence[str] = (),
        ) -> None:
            """往本主人的真实记忆里写入人物与组织实体。"""
            for name in people:
                await memory.entities_svc.create(scope, kind="person", name=name, label=OWNER_LABEL)
            for name in organizations:
                await memory.entities_svc.create(scope, kind="organization", name=name, label=OWNER_LABEL)

        return EvolutionHarness(api=service, add_message=conv.add, remember=remember)


class TestEvolutionServiceMemory(_EvolutionBase):
    """内存存储跑通 ``EvolutionContract``。"""

    @pytest.fixture(autouse=True)
    def _env(self) -> None:
        """每条用例开一份新内存存储。"""
        self.storage = MemoryStorage(clock=lambda: T0)


class TestEvolutionServiceSqlite(_EvolutionBase):
    """SQLite 存储跑通 ``EvolutionContract``。"""

    @pytest.fixture(autouse=True)
    async def _env(self, tmp_path: Path) -> AsyncIterator[None]:
        """每条用例开一个临时 SQLite 库。"""
        storage = await SqliteStorage.open(tmp_path / "evo.db", blob_dir=tmp_path / "blobs")
        self.storage = storage
        try:
            yield
        finally:
            await storage.close()


class TestEvolutionServicePostgres(_EvolutionBase):
    """Postgres 存储（行级安全按主人隔离）跑通 ``EvolutionContract``。"""

    @pytest.fixture(autouse=True)
    async def _env(self, postgres_dsn: str, tmp_path: Path) -> AsyncIterator[None]:
        """开用完即删的 schema 与运行时角色。"""
        async with pg_storage(postgres_dsn, tmp_path / "blobs") as (storage, _):
            self.storage = storage
            yield
