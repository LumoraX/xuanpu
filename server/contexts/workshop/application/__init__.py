"""工坊上下文的应用层。"""

from __future__ import annotations

from collections.abc import Callable

type Provider[T] = Callable[[], T]
"""延迟取端口：构造时端口可能还没装好，用时才取（组合根里是 ``Lazy.get`` 或 ``_Built``）。"""
