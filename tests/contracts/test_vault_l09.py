"""L9 的真资料库过 ``VaultContract``。"""

from __future__ import annotations

from datetime import UTC, datetime

from server.contexts.vault.application.service import VaultService
from server.kernel.storage.memory import MemoryStorage
from tests.contracts.vault_suite import VaultContract


class TestVaultService(VaultContract):
    """真实现的契约用例。"""

    def make_vault(self) -> VaultService:
        """造一个空的资料库，固定时钟。"""
        return VaultService(MemoryStorage(), clock=lambda: datetime(2026, 11, 30, tzinfo=UTC))
