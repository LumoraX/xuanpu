"""``xuanpu up`` 的迁移与启动、本机找回口令（L2 设计稿第 5.2 节）。

``serve``：组合根先收尾（缺端口在碰库之前就报出来）→ 拿单实例锁（已有实例在跑就拒绝，什么都不迁）→ 把核心存储与各线声明的集合迁到最新 → 打开平台
（SQLite 控制面打开即迁 ``selfhost``）→ 建应用 → 在组合根就绪时经 ``OwnerBootstrap`` 打印首位主人的
设置链接与地址 → 前台跑 HTTP 服务。``reset_link``：先拿单实例锁（服务开着时拒绝），再同样组合、交出平台端口、跑起组合根，
不起 HTTP，只向 ``OwnerBootstrap`` 要一条找回链接。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence  # noqa: TC003 —— 默认参数的标注
from typing import TYPE_CHECKING

from server.composition import MissingPort, compose_all, platform_port_impls
from server.kernel.owner.ports import OwnerBootstrap

if TYPE_CHECKING:
    from pathlib import Path

    from fastapi import FastAPI

    from server.composition import Composer
    from server.kernel.config import ServerConfig
    from server.platform import Platform

__all__ = ["LID_NOTICE", "print_now", "reset_link", "serve"]

LID_NOTICE = "装在自己电脑上时，电脑合上就停，再打开接着办"
"""起服务时必打的一句：自托管在笔记本上，合盖即停。"""

Announce = Callable[[str], None]
RunServer = Callable[["FastAPI", "ServerConfig"], Awaitable[None]]


def print_now(line: str) -> None:
    """打印一行并立刻冲出去：标准输出是管道或日志文件时 Python 按块缓冲，常驻的服务填不满缓冲区，
    设置链接就一直出不来（验收脚本读管道、launchd 写日志文件都是这种情况）。"""
    print(line, flush=True)


async def run_uvicorn(app: FastAPI, config: ServerConfig) -> None:
    """前台跑 uvicorn，直到收到终止信号。"""
    import uvicorn

    from cli.main import uvicorn_config

    await uvicorn.Server(uvicorn_config(app, config)).serve()


def _console_dir() -> Path | None:
    """控制台的静态目录；没装前端包就不挂（与 ``xuanpu serve`` 相同）。"""
    try:
        from web import static_dir
    except ImportError:
        return None
    return static_dir()


def _address(config: ServerConfig) -> str:
    """打印给人看的地址：配了对外地址用它，否则用监听地址。"""
    return config.public_url or f"http://{config.listen.host}:{config.listen.port}"


def _has_port(composer: Composer, port_type: type[object]) -> bool:
    """组合根里有没有人交出（或会交出）这个端口。"""
    return port_type in composer.ports() or port_type in composer.promised_ports()


async def _migrate(config: ServerConfig, composer: Composer, announce: Announce) -> None:
    """把核心存储与组合模块声明的迁移集合迁到最新，打印执行了哪些。"""
    from server.kernel.storage.opening import migrate_core

    executed = await migrate_core(config.v1.core, data_dir=config.data_dir,
                                  migration_sets=composer.migration_sets())
    for migration in executed:
        announce(f"已执行迁移 {migration.migration_set}/{migration.version:04d}_{migration.name}")


def _announcer(config: ServerConfig, announce: Announce) -> Callable[[Composer], Awaitable[None]]:
    """组合根就绪时的回调：设置链接（还没有主人时）、地址、合盖提示。"""

    async def on_ready(composer: Composer) -> None:
        """资源都打开之后调：此时资源交出的 ``OwnerBootstrap`` 也取得到。"""
        try:
            bootstrap = composer.port(OwnerBootstrap)
        except MissingPort:
            # 主人线（L1）还没接上：已有主人的照样能用，只是打不出首位主人的设置链接
            announce("提醒：组合根里没有 OwnerBootstrap（主人线 L1 还没接上），打不出首位主人的"
                     "设置链接；服务照常起")
        else:
            link = await bootstrap.setup_link()
            if link is not None:
                announce(f"首位主人的设置链接：{link}")
        announce(f"玄圃的地址：{_address(config)}")
        announce(LID_NOTICE)

    return on_ready


def _provide_platform(composer: Composer, platform: Platform) -> None:
    """把平台端口交给组合根；组合模块已交出的（测试的假实现）不再交。"""
    for port_type, impl in platform_port_impls(platform).items():
        if port_type not in composer.ports():
            composer.provide_platform(port_type, impl)


async def serve(config: ServerConfig, *, modules: Sequence[str] | None = None,
                announce: Announce = print_now, run_server: RunServer = run_uvicorn) -> int:
    """迁移、组合、打开平台、前台跑服务，直到收到终止信号。

    Args:
        config: 完整配置。
        modules: 组合模块；不给就是 ``server/composition/`` 下的全部（只给测试用）。
        announce: 打印一行给人看的话；缺省立刻冲出（见 ``print_now``）。
        run_server: 跑 HTTP 服务；缺省 uvicorn，测试换成只跑一遍生命周期的。

    Raises:
        MissingPort: 组合根缺端口（``OwnerBootstrap`` 除外：缺它只提醒，照常起）。
        InstanceLockHeld: 同一数据目录（或控制面库）上已有实例在跑；此时什么迁移都没跑。
    """
    from server.api import create_app
    from server.bootstrap import instance_guard, open_platform

    composer = compose_all(config, modules=modules)
    # 先拿单实例锁再迁移：第二个实例不能在被拒之前就迁了正在跑的那个实例的库
    guard = instance_guard(config)
    await guard.acquire()
    try:
        await _migrate(config, composer, announce)
    except BaseException:
        await guard.close()
        raise
    composer.on_ready(_announcer(config, announce))
    async with open_platform(config, guard=guard) as platform:
        app = create_app(platform, console_dir=_console_dir(), composer=composer)
        await run_server(app, config)
    return 0


async def reset_link(config: ServerConfig, email: str, *,
                     modules: Sequence[str] | None = None) -> str:
    """本机找回口令：给这个邮箱的主人造一条找回链接，不起 HTTP。

    组合根跑起来会启动工作者（派工、事件分发），等于又起了一个实例，所以先拿单实例锁：
    服务开着时拒绝，让主人先停服务，免得两边互相把对方在跑的派工重新排队。

    Raises:
        MissingPort: 组合根里没有 ``OwnerBootstrap``（主人线还没接上），或缺别的端口。
        InstanceLockHeld: 同一数据目录（或控制面库）上已有实例在跑。
    """
    from server.bootstrap import instance_guard, open_platform

    composer = compose_all(config, modules=modules)
    if not _has_port(composer, OwnerBootstrap):
        raise MissingPort([OwnerBootstrap])
    guard = instance_guard(config)
    await guard.acquire()
    try:
        await _migrate(config, composer, lambda _: None)
        async with open_platform(config, guard=guard) as platform:
            _provide_platform(composer, platform)
            async with composer.run():
                bootstrap: OwnerBootstrap = composer.port(OwnerBootstrap)
                return await bootstrap.reset_link(email)
    finally:
        await guard.close()
