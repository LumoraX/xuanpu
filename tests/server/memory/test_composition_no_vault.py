"""资料库还没接上时记忆照样组合得起来：主干上 ``VaultApi`` 还没有真实现。

只有从资料库的文件导入用到它，那时抛 ``VaultUnavailable``（503，给主人看的一句话），不悄悄当作空。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from server.composition import compose_all
from server.contexts.memory.api import MemoryApi
from server.contexts.memory.application.service import MemoryService
from server.contexts.memory.domain.errors import VaultUnavailable
from server.contexts.vault.api import VaultApi
from server.kernel.commands import CommandBus
from server.kernel.errors import PlatformError
from tests.fakes.composition_filler import fake_ports
from tests.server.test_v1_wiring import config

from ._env import A

if TYPE_CHECKING:
    from server.composition import Composer


def compose(composer: Composer) -> None:
    """补上除资料库以外、还没交出的端口的假实现。"""
    taken = set(composer.ports()) | composer.promised_ports()
    for port_type, impl in fake_ports().items():
        if port_type not in taken and port_type is not VaultApi:
            composer.provide(port_type, impl)


async def test_composes_without_vault_and_file_import_says_so() -> None:
    """没有资料库：收尾成功；从文件导入抛 VaultUnavailable（平台错误、503），说清缺的是资料库。"""
    composer = compose_all(config(), modules=["server.composition.memory", __name__])
    assert VaultApi not in composer.ports()
    service = composer.port(MemoryApi)
    assert isinstance(service, MemoryService)
    with pytest.raises(VaultUnavailable, match="资料库"):
        await service.imports.notes_from_file(A, "fil_1", batch_id="imp_1")
    bus = composer.port(CommandBus)
    for name, payload in (("memory.import_notes", {"file_id": "fil_1"}),
                          ("memory.import_contacts", {"source": "file", "file_id": "fil_1"})):
        with pytest.raises(VaultUnavailable) as info:
            await bus.dispatch(A, name, payload)
        assert isinstance(info.value, PlatformError) and info.value.status == 503
