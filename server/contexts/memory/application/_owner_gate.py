"""记忆命令的主人闸：哪些改动只能由主人亲口定（设计稿 5.3，合并评审的要求）。

- **主人可信度**（``require_owner_words``）：这次用到的数据都是主人可信度。管家转述主人在对话里
  亲口说的（标签是主人的）可以；用到推演、外部或已证实（不是主人亲口）的不行。改正、偏好，以及
  撤回、忘掉、合并、改名这些动到主人说过或证实过的东西的命令都要过它。
- **主人定的**（``require_owner``）：另要执行者是主人本人，或来源是「主人自己说的」（撤回登记处
  派发反向命令时就是这样）。证实、以 ``verified`` 记一条、撤回专用的还原命令要过它。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from server.contexts.memory.api import ProvenanceViolation
from server.kernel.gate.ports import Origin
from server.kernel.scope import Label

if TYPE_CHECKING:
    from collections.abc import Sequence

    from server.kernel.commands import CommandContext
    from server.kernel.scope import Scope

__all__ = ["has_external", "owner_decides", "record_label", "require_owner",
           "require_owner_words"]

_TRUST_RANK = {"owner": 0, "verified": 1, "inferred": 2, "external": 3}
"""可信度从高到低；新记录取这次用到的数据里最不可信的。"""
_SENSITIVITY_RANK = {"normal": 0, "private": 1, "secret": 2}


def has_external(labels: Sequence[Label]) -> bool:
    """这次用到的数据里有没有外部内容。"""
    return any(label.trust == "external" for label in labels)


def record_label(scope: Scope, labels: Sequence[Label]) -> Label:
    """新记录的标签：本隔间；可信度取最不可信的一个（有外部就是 external），敏感度取最高的。

    没有标签时（不会发生：总线对主人缺省主人标签，对别人缺省外部标签）用主人标签。
    """
    if not labels:
        return Label(scope.compartment, "owner")
    trust = max((label.trust for label in labels), key=_TRUST_RANK.__getitem__)
    sensitivity = max((label.sensitivity for label in labels),
                      key=_SENSITIVITY_RANK.__getitem__)
    return Label(scope.compartment, trust, sensitivity)


def owner_decides(scope: Scope, ctx: CommandContext) -> bool:
    """这次是不是主人自己定的：执行者是主人本人或来源是「主人自己说的」，且用到的数据都是主人可信度。

    只看来源不够：来源是调用方自己报的，管家报 ``owner_said`` 却带着推演标签时不算。
    """
    actor = scope.actor
    owner = (actor.kind == "owner" and actor.id == scope.owner_id) \
        or ctx.origin == Origin.OWNER_SAID
    return owner and record_label(scope, ctx.labels).trust == "owner"


def require_owner(scope: Scope, ctx: CommandContext) -> None:
    """只有主人能定的改动：不是主人定的抛 ``ProvenanceViolation``。"""
    if not owner_decides(scope, ctx):
        raise ProvenanceViolation("只有主人能证实或还原记忆")


def require_owner_words(scope: Scope, ctx: CommandContext) -> None:
    """这次用到的数据必须都是主人可信度，否则抛 ``ProvenanceViolation``（见模块说明）。"""
    if record_label(scope, ctx.labels).trust != "owner":
        raise ProvenanceViolation("只有主人亲口说的才能改、撤或忘主人说过的记忆")
