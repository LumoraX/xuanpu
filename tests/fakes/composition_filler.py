"""把还缺的端口补上假实现：只补「既没交出、也不会有」的（``Composer.promised_ports()`` 之外的）。

放在模块清单的最后（``compose_all(config, modules=[*lane_modules(), "tests.fakes.composition_filler"])``）：
各线真的组合模块先接上自己的实现与命令，这里只把还没人实现的端口补齐，于是收尾时命令都会登记进
命令总线——没有表单、没声明效应的命令在这一步就让组合失败（规范第 6 节的 CI 检查）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from tests.fakes.composition import fake_ports

if TYPE_CHECKING:
    from server.composition import Composer


def compose(composer: Composer) -> None:
    """只给没交出、也不会有的端口接上假实现；第二、三版开着时新端口也补（W3-0 契约稿第 11.2 节、
    W4-0 契约稿第 11 节）。"""
    taken = set(composer.ports()) | composer.promised_ports()
    for port_type, impl in fake_ports(v2=composer.v2_active(),
                                      v3=composer.v3_active()).items():
        if port_type not in taken:
            composer.provide(port_type, impl)
