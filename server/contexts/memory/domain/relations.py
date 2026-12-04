"""关系投影的纯规则（N5 设计稿 5.2、5.3）：边与名字节点的 id、最弱出处、最严标签。

边有三种：``rel.*`` 断言（值是实体 id）、``works_at``（值是实体 id 时连实体，值是名字时连到组织实体或
同名的名字节点）、提及（``mentions``，推演）。名字节点的 id 只含哈希，显示名读时从撑起它的断言取。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from server.contexts.memory.domain.model import PROVENANCE_RANK
from server.contexts.memory.domain.names import normalize
from server.kernel.scope import Label

if TYPE_CHECKING:
    from collections.abc import Iterable

    from server.contexts.memory.api import Provenance
    from server.kernel.scope import Compartment

__all__ = ["MENTIONS", "Edge", "EdgeBy", "NodeKind", "compartment_key", "name_node_id",
           "relation_id", "strictest", "weakest"]

MENTIONS = "mentions"
"""提及边的谓词。"""

EdgeBy = Literal["owner", "butler", "derived"]
NodeKind = Literal["entity", "name"]

_TRUST_RANK: dict[str, int] = {"owner": 0, "verified": 1, "inferred": 2, "external": 3}
_SENSITIVITY_RANK: dict[str, int] = {"normal": 0, "private": 1, "secret": 2}


def compartment_key(compartment: Compartment) -> str:
    """隔间的稳定串：``private`` 或 ``realm:<id>``。"""
    return compartment.kind if compartment.realm_id is None else f"realm:{compartment.realm_id}"


def relation_id(subject_id: str, predicate: str, object_id: str) -> str:
    """边 id：``rln_`` 加（主语|谓词|客体）的 sha256 前 24 位。"""
    digest = hashlib.sha256(f"{subject_id}|{predicate}|{object_id}".encode()).hexdigest()
    return f"rln_{digest[:24]}"


def name_node_id(compartment: Compartment, name: str) -> str:
    """名字节点 id：``nm_`` 加（隔间|规范化名字）的 sha256 前 24 位。"""
    key = f"{compartment_key(compartment)}|{normalize(name)}"
    return f"nm_{hashlib.sha256(key.encode()).hexdigest()[:24]}"


def weakest(provenances: Iterable[Provenance]) -> Provenance:
    """最弱的出处：推演 < 待核实 < 已证实 < 主人说的。"""
    return max(provenances, key=lambda p: PROVENANCE_RANK[p])


def strictest(labels: Iterable[Label]) -> Label:
    """最严的标签：可信度、敏感度各取最严，隔间取第一个（同一条路上的都在一个隔间）。"""
    items = list(labels)
    if not items:
        raise ValueError("至少要一个标签")
    trust = max((lb.trust for lb in items), key=lambda t: _TRUST_RANK[t])
    sensitivity = max((lb.sensitivity for lb in items), key=lambda s: _SENSITIVITY_RANK[s])
    return Label(items[0].compartment, trust, sensitivity)


@dataclass(frozen=True)
class Edge:
    """关系投影里的一条边（文档 ``memory.relation``）。

    Attributes:
        id: ``relation_id(subject_id, predicate, object_id)``。
        subject_id: ``ent_…``。
        predicate: ``rel.*``、``works_at`` 或 ``mentions``。
        object_id: ``ent_…`` 或名字节点 ``nm_…``。
        object_kind: 客体是实体还是名字节点。
        assertion_ids: 撑起它的断言；空了就删边。
        by: 主人连的、管家连的、推演出来的。
        provenance: 撑起它的断言里最弱的；推演一律 ``inferred``。
        state: ``suppressed`` 是主人断开过的推演边，不再推出来。
        label: 撑起它的断言里最严的。
    """

    id: str
    subject_id: str
    predicate: str
    object_id: str
    object_kind: NodeKind
    assertion_ids: tuple[str, ...]
    by: EdgeBy
    provenance: Provenance
    state: Literal["active", "suppressed"]
    label: Label

    def other(self, node: str) -> str:
        """从 ``node`` 出发走这条边到的另一头。"""
        return self.object_id if node == self.subject_id else self.subject_id
