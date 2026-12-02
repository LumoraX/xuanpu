"""标签合并：成果与派工的标签取输入里最严的。

与资料库 ``vault/domain/files.strictest`` 同一口径；工坊只许经资料库的 ``api`` 往来，
不能 import 它的领域层，故在这里另写一份。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from server.kernel.scope import Label

if TYPE_CHECKING:
    from collections.abc import Iterable

    from server.kernel.scope import Compartment

_TRUST_ORDER = ("owner", "verified", "inferred", "external")
_SENSITIVITY_ORDER = ("normal", "private", "secret")


def strictest(labels: Iterable[Label], *, compartment: Compartment) -> Label:
    """取最严的标签：trust 外来 > 推断 > 核实 > 主人，sensitivity 机密 > 私密 > 普通。

    一个标签都没有就是本隔间的主人标签；混了别的隔间抛 ``ValueError``。
    """
    items = list(labels)
    if not items:
        return Label(compartment, "owner")
    if any(item.compartment != compartment for item in items):
        raise ValueError("不能把不同隔间的标签合并")
    trust = max((item.trust for item in items), key=_TRUST_ORDER.index)
    sensitivity = max((item.sensitivity for item in items), key=_SENSITIVITY_ORDER.index)
    return Label(compartment, trust, sensitivity)


def artifact_label(labels: Iterable[Label], *, compartment: Compartment) -> Label:
    """成果的标签：输入里最严的，且 trust 不高于 ``inferred``。

    成果是模型写的，哪怕输入全是主人的，内容也只是推断，所以成果至多是 ``inferred``，不能以
    ``owner`` 去过闸门 R1。交代本身的标签（``JobSpec.labels``）在派工时已并进派工文档的标签，
    调用方把它与输入的标签一起传进来。
    """
    return strictest((*labels, Label(compartment, "inferred")), compartment=compartment)


def model_input_labels(inputs: Iterable[Label], job_label: Label) -> tuple[Label, ...]:
    """交给模型的输入标签：输入文件各自的标签，派工文档的标签比它们都严时再补上它。

    派工文档的标签含交代本身的标签（如外来）：模型调用要看得到，闸门才能按外部内容判；
    比输入都不严（只是输入合并出来的）就不重复补。
    """
    items = tuple(inputs)
    if strictest(items, compartment=job_label.compartment) == job_label:
        return items
    return (*items, job_label)
