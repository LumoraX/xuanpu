"""连接上下文的应用层：平台应用凭据、令牌保管与刷新、授权流程；这里放各服务共用的类型别名。"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

Clock = Callable[[], datetime]
"""时钟：返回带时区的当前时间，测试里注入假时钟。"""

type Provider[T] = Callable[[], T]
"""延迟取端口：构造时端口可能还没装好，用时才取（组合根里是 ``Lazy.get``）。"""
