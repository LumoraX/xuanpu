"""测试用组合模块：除通知线的两个端口外全部接假实现（第二版开着时连第 3 波的新端口一起）。

与 ``server.composition.notify``、``server.composition.push`` 一起组合，验证推送的接线与 HTTP。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from server.kernel.notify.ports import Notifier, TransactionalMail
from tests.fakes.composition import wire

if TYPE_CHECKING:
    from server.composition import Composer


def compose(composer: Composer) -> None:
    """接上除 ``Notifier``、``TransactionalMail`` 以外的全部假实现。"""
    wire(composer, without={Notifier, TransactionalMail}, v2=composer.v2_active())
