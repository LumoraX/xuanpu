"""组合模块（测试用）：登记 N1 四条对外命令的同名假命令（N1 合入之前，评测组合里没有它们）。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from tests.server.governance.grants.rig import fake_oc_specs

if TYPE_CHECKING:
    from server.composition import Composer


def compose(composer: Composer) -> None:
    """授权段生效、且还没人登记同名命令时登记假命令。"""
    if not composer.v2_active("grants"):
        return
    for spec in fake_oc_specs():
        if spec.name not in composer.commands():
            composer.register_command(spec)
