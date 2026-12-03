"""命令行子命令的自动发现（规范第 10 节）。

本包里每个公开模块（不以 ``_`` 开头）都要有 ``register(subparsers) -> None``，在里面
``subparsers.add_parser(...)`` 并 ``set_defaults(handler=...)``。``cli/main.py`` 建好内置子命令后调
``discover``，按文件名顺序登记；第一版各线加 ``cli/commands/<名字>.py`` 即可，不改 ``cli/main.py``。
"""

from __future__ import annotations

import importlib
import pkgutil
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import argparse

__all__ = ["discover"]


def discover(subparsers: argparse._SubParsersAction[Any]) -> None:
    """按文件名顺序导入本包的公开模块，调它们的 ``register(subparsers)``。

    Raises:
        TypeError: 模块没有 ``register``——写了文件却忘了登记，要响，不悄悄跳过。
    """
    for module in sorted(pkgutil.iter_modules(__path__), key=lambda m: m.name):
        if module.name.startswith("_"):
            continue
        path = f"{__name__}.{module.name}"
        register = getattr(importlib.import_module(path), "register", None)
        if register is None:
            raise TypeError(f"子命令模块 {path} 没有 register(subparsers) 函数")
        register(subparsers)
