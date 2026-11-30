"""文件名顺序在后的组合模块：别的端口接假实现，``Storage`` 与 ``Gate`` 经异步资源提供。

两项资源按登记顺序打开、倒序关掉，都记进 ``composition_lazy_a.EVENTS``。
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

from server.kernel.commands import CommandBus
from server.kernel.gate.ports import Gate
from server.kernel.storage.memory import MemoryStorage
from server.kernel.storage.ports import Storage
from tests.fakes.composition import START, wire
from tests.fakes.composition_lazy_a import EVENTS
from tests.fakes.gate import TableGate
from tests.fakes.models import FakeBudget

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from server.composition import Composer
    from server.kernel.config import ServerConfig


@asynccontextmanager
async def open_storage(config: ServerConfig) -> AsyncIterator[MemoryStorage]:
    """「打开」存储。"""
    del config
    EVENTS.append("open:storage")
    try:
        yield MemoryStorage(clock=lambda: START)
    finally:
        EVENTS.append("close:storage")


@asynccontextmanager
async def open_gate(config: ServerConfig) -> AsyncIterator[TableGate]:
    """「打开」闸门：命令总线要等它打开后才接得上。"""
    del config
    EVENTS.append("open:gate")
    try:
        yield TableGate(FakeBudget())
    finally:
        EVENTS.append("close:gate")


def compose(composer: Composer) -> None:
    """其余端口接假实现；存储与闸门经资源提供，命令总线由组合根在资源打开后造。"""
    wire(composer, without={Storage, Gate, CommandBus})
    composer.add_resource("storage", open_storage, provides=Storage)
    composer.add_resource("gate", open_gate, provides=Gate)
