"""记忆的应用层：账本、实体、导入、命令处理与旧数据映射，编排领域规则与存储端口。

这里放各服务共用的类型别名与上限配置。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

__all__ = ["Clock", "Limits", "Provider"]

type Clock = Callable[[], datetime]
"""时钟：返回带时区的当前时间，测试里注入假时钟。"""

type Provider[T] = Callable[[], T]
"""延迟取端口：构造时端口可能还没装好，用时才取（组合根里是 ``Lazy.get``）。"""


@dataclass(frozen=True)
class Limits:
    """每位主人的记忆上限（设计稿 5.9）；满足 ``adapters.documents.QuotaLimits``。"""

    max_entities: int = 10_000
    max_assertions: int = 100_000
