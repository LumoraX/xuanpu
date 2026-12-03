"""标签的合并与「看不到原始标签」时用的标签（CaMeL：外来与未核实的不进下一轮规划）。

- ``UNVERIFIED_LABEL``：引了别线的标题（待办、日程、承诺、闸门摘要），又看不到那条记录本身的
  标签时用 ``trust="inferred"``：不当主人的话，也不进下一轮的规划。
- ``seen_label``：别线交回了存着的标签就用它；没交回（``None``）才降级成 ``UNVERIFIED_LABEL``。
- ``join_labels``：一条回复、晨报或摘要用到了几样数据时，整条的标签取最严的：可信度按
  external > inferred > verified > owner 取最差的，敏感度取最高的，隔间随最严的那一样。

内核的 ``server.kernel.scope`` 只有 ``Label`` 本身，没有合并的工具，所以放在这里。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from server.kernel.scope import Compartment, Label

if TYPE_CHECKING:
    from collections.abc import Iterable

UNVERIFIED_LABEL = Label(Compartment.private(), "inferred")
"""引了别线标题、又看不到那条记录标签时用：不当主人的话，也不进下一轮的规划。"""

_TRUST_RANK = {"owner": 0, "verified": 1, "inferred": 2, "external": 3}
"""可信度由好到差的次序：越大越不可信。"""
_SENSITIVITY_RANK = {"normal": 0, "private": 1, "secret": 2}
"""敏感度由低到高的次序。"""


def _strictness(label: Label) -> tuple[int, int, int]:
    """一样标签有多严：先比可信度，再比敏感度，再比隔间（组织隔间比私人隔间严）。"""
    realm = 1 if label.compartment.kind == "realm" else 0
    return (_TRUST_RANK[label.trust], _SENSITIVITY_RANK[label.sensitivity], realm)


def join_labels(labels: Iterable[Label]) -> Label:
    """几样数据合在一起时的标签：最差的可信度、最高的敏感度、最严那一样的隔间。

    Raises:
        ValueError: 一样标签都没给——调用方没如实交代用到了什么，是程序员的错。
    """
    items = list(labels)
    if not items:
        raise ValueError("join_labels 至少要一样标签")
    strictest = max(items, key=_strictness)
    trust = max((lab.trust for lab in items), key=_TRUST_RANK.__getitem__)
    sensitivity = max((lab.sensitivity for lab in items), key=_SENSITIVITY_RANK.__getitem__)
    return Label(strictest.compartment, trust, sensitivity)


def seen_label(label: Label | None) -> Label:
    """引用别线一条记录时用的标签：交回了存着的标签就照用；没交回才按 ``UNVERIFIED_LABEL`` 标。

    ``None`` 不是「没问题」：是那条线（或它的旧实现、假实现）没交回标签。降级成 ``inferred`` 是
    有意的、写明的处理——不当主人的话，也不进下一轮规划——不是悄悄吞掉。
    """
    return UNVERIFIED_LABEL if label is None else label
