"""要平台端口的假组合：除平台端口外全接假实现，并 ``require`` 全部平台端口。

``compose_all`` 收尾时平台端口算作会有的；应用的生命周期交出它们之后，就绪回调里取得到——
取到的实现记进 ``RESOLVED``，测试据此断言拿到的就是平台的那几样。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from server.composition import PLATFORM_PORTS
from tests.fakes.composition import wire

if TYPE_CHECKING:
    from server.composition import Composer

RESOLVED: dict[type[Any], object] = {}
"""就绪回调里取到的平台端口实现。"""


def compose(composer: Composer) -> None:
    """接上平台端口以外的假实现，要全部平台端口，就绪时取出来记下。"""
    wire(composer, without=set(PLATFORM_PORTS))
    lazies = [composer.require(port_type) for port_type in PLATFORM_PORTS]

    def ready(_: Composer) -> None:
        """资源打开、平台端口交出之后取。"""
        RESOLVED.clear()
        RESOLVED.update({lazy.port_type: lazy.get() for lazy in lazies})

    composer.on_ready(ready)
