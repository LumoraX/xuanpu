"""端到端夹具照 ``xuanpu up`` 的顺序起停：先拿单实例锁再迁移；重启放锁再重拿。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from cli.commands import _up_run
from server.kernel.runtime.instance_guard import FileInstanceGuard, InstanceLockHeld
from tests.e2e.v1.conftest import V1World

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


async def _held(data_dir: Path) -> bool:
    """数据目录上的单实例锁此刻有没有人拿着（试拿一下，拿到就马上放）。"""
    probe = FileInstanceGuard(data_dir)
    try:
        await probe.acquire()
    except InstanceLockHeld:
        return True
    await probe.close()
    return False


async def test_lock_taken_before_migrate_and_retaken_on_restart(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """每次迁移时锁已经拿着；停下之后锁放掉；重启后又拿着。"""
    seen: list[bool] = []
    migrate = _up_run._migrate

    async def checking_migrate(config: Any, *args: Any) -> None:
        """迁移前看锁。"""
        seen.append(await _held(config.data_dir))
        await migrate(config, *args)

    monkeypatch.setattr(_up_run, "_migrate", checking_migrate)
    world = V1World(tmp_path / "data")
    await world.start()
    try:
        assert await _held(world.data_dir)
        await world.stop()
        assert not await _held(world.data_dir)
        await world.start()
        await world.restart()
        assert await _held(world.data_dir)
    finally:
        await world.stop()
    assert seen == [True, True, True]
