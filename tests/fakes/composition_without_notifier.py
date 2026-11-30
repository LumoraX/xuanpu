"""少接一个端口的假组合：除了 ``Notifier`` 全接上，却又 ``require`` 了它——``compose_all`` 要报缺。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from server.kernel.notify.ports import Notifier
from tests.fakes.composition import wire

if TYPE_CHECKING:
    from server.composition import Composer


def compose(composer: Composer) -> None:
    """接上除 ``Notifier`` 以外的假实现，并声明要用 ``Notifier``。"""
    wire(composer, without={Notifier})
    composer.require(Notifier)
