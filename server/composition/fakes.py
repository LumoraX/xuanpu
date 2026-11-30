"""假实现的接线：W0b 起的约定是放在 ``tests/fakes/composition.py``，本模块不接任何东西。

规范第 10 节原写「在 ``server/composition/fakes.py`` 里把全部端口先接上假实现」，但假实现都在
``tests/fakes/`` 下，``server`` 下的代码不能 import ``tests``。所以：

- 测试用 ``compose_all(config, modules=["tests.fakes.composition"])`` 把全部端口接上假实现；
- 正式进程里开关关着时 ``compose_all`` 不调任何组合模块，``/v2`` 一律 404，不需要假实现；
- 本模块留作占位，``compose`` 什么都不做；不要往这里加假实现。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from server.composition import Composer


def compose(composer: Composer) -> None:
    """什么都不接：假实现的接线在 ``tests/fakes/composition.py``。"""
